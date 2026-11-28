// SPDX-License-Identifier: Apache-2.0

//! Receive a sealed JSON body over a private Linux Unix socket and run the Axum route.

use std::fs;
use std::io;
use std::mem::{MaybeUninit, size_of};
use std::os::fd::{AsRawFd, FromRawFd, OwnedFd, RawFd};
use std::os::unix::fs::{MetadataExt, PermissionsExt};
use std::path::PathBuf;
use std::ptr::NonNull;
use std::time::Duration;

use anyhow::{Context as _, Result, bail};
use axum::Router;
use axum::body::{Body, Bytes};
use axum::http::{Request, header};
use http_body::Body as _;
use tokio::io::{AsyncWriteExt as _, Interest};
use tokio::net::{UnixListener, UnixStream};
use tokio::task::JoinSet;
use tokio::time::timeout;
use tokio_util::sync::CancellationToken;
use tower::ServiceExt as _;
use tracing::{debug, info};

const MAX_BODY: usize = 8 * 1024 * 1024;
const MAX_ACTIVE: usize = 32;
const RECEIVE_TIMEOUT: Duration = Duration::from_secs(5);
const WRITE_TIMEOUT: Duration = Duration::from_secs(30);
const REQUIRED_SEALS: libc::c_int =
    libc::F_SEAL_SEAL | libc::F_SEAL_SHRINK | libc::F_SEAL_GROW | libc::F_SEAL_WRITE;

pub(crate) struct Ingress {
    listener: UnixListener,
    path: PathBuf,
}

impl Ingress {
    pub(crate) fn from_env() -> Result<Option<Self>> {
        let Some(path) = std::env::var_os("VLLM_REQUEST_FD_SOCKET").map(PathBuf::from) else {
            return Ok(None);
        };
        let parent = path.parent().context("missing FD socket parent")?;
        let metadata = fs::symlink_metadata(parent).context("stat FD socket parent")?;
        // SAFETY: geteuid takes no arguments and has no additional preconditions.
        let uid = unsafe { libc::geteuid() };
        if !path.is_absolute() || !metadata.is_dir() || metadata.uid() != uid
            || metadata.mode() & 0o777 != 0o700
        {
            bail!("FD socket requires an absolute path in an owned mode-0700 directory");
        }
        let listener = UnixListener::bind(&path).context("bind request FD socket")?;
        let ingress = Self { listener, path };
        fs::set_permissions(&ingress.path, fs::Permissions::from_mode(0o600))
            .context("set request FD socket permissions")?;
        Ok(Some(ingress))
    }

    pub(crate) async fn serve(self, app: Router, route: &'static str, shutdown: CancellationToken) {
        info!(path = %self.path.display(), route, "vLLM request FD ingress is ready");
        let mut jobs = JoinSet::new();
        loop {
            tokio::select! {
                biased;
                _ = shutdown.cancelled() => break,
                Some(_) = jobs.join_next(), if !jobs.is_empty() => {},
                accepted = self.listener.accept(), if jobs.len() < MAX_ACTIVE => {
                    match accepted {
                        Ok((stream, _)) => {
                            let app = app.clone();
                            jobs.spawn(async move {
                                if let Err(error) = serve_one(stream, app, route).await {
                                    debug!(%error, "request FD connection closed");
                                }
                            });
                        }
                        Err(error) => {
                            tracing::warn!(%error, "request FD accept failed");
                            tokio::time::sleep(Duration::from_millis(100)).await;
                        }
                    }
                }
            }
        }
        jobs.shutdown().await;
    }
}

impl Drop for Ingress {
    fn drop(&mut self) {
        let _ = fs::remove_file(&self.path);
    }
}

async fn serve_one(mut stream: UnixStream, app: Router, route: &'static str) -> Result<()> {
    // SAFETY: geteuid takes no arguments and has no additional preconditions.
    if stream.peer_cred()?.uid() != unsafe { libc::geteuid() } {
        bail!("request FD peer is not the frontend user");
    }
    let mapped = timeout(RECEIVE_TIMEOUT, stream.async_io(Interest::READABLE, || {
        receive(stream.as_raw_fd())
    }))
    .await
    .context("waiting for request FD")?
    .and_then(Mapped::new);
    let mapped = match mapped {
        Ok(mapped) => mapped,
        Err(error) => {
            timeout(WRITE_TIMEOUT, stream.write_all(&400_u16.to_be_bytes())).await??;
            return Err(error.into());
        }
    };
    debug!(bytes = mapped.len, route, "vLLM mapped a sealed request body");
    let request = Request::post(route)
        .header(header::CONTENT_TYPE, "application/json")
        .body(Body::from(Bytes::from_owner(mapped)))?;
    let response = app.oneshot(request).await?;
    timeout(WRITE_TIMEOUT, stream.write_all(&response.status().as_u16().to_be_bytes())).await??;
    let mut body = response.into_body();
    while let Some(frame) = std::future::poll_fn(|cx| std::pin::Pin::new(&mut body).poll_frame(cx)).await {
        if let Ok(chunk) = frame?.into_data() {
            timeout(WRITE_TIMEOUT, stream.write_all(&chunk)).await??;
        }
    }
    timeout(WRITE_TIMEOUT, stream.shutdown()).await??;
    Ok(())
}

/// Receive version byte 1 plus exactly one CLOEXEC descriptor. Own every received FD
/// before checking the frame so malformed requests cannot leak descriptors.
fn receive(socket: RawFd) -> io::Result<OwnedFd> {
    let mut byte = 0_u8;
    let mut payload = libc::iovec { iov_base: (&mut byte as *mut u8).cast(), iov_len: 1 };
    // A usize array supplies the required cmsghdr alignment and room for extra rights.
    let mut control = [0_usize; 16];
    // SAFETY: zero is a valid initial msghdr. recvmsg writes only into the supplied buffers.
    let mut message: libc::msghdr = unsafe { std::mem::zeroed() };
    message.msg_iov = &mut payload;
    message.msg_iovlen = 1;
    message.msg_control = control.as_mut_ptr().cast();
    message.msg_controllen = std::mem::size_of_val(&control);
    // SAFETY: message and both buffers remain live for the syscall.
    let length = unsafe { libc::recvmsg(socket, &mut message, libc::MSG_CMSG_CLOEXEC) };
    if length < 0 {
        return Err(io::Error::last_os_error());
    }
    let mut rights = Vec::new();
    // SAFETY: iterate the ancillary messages validated and emitted by the kernel.
    unsafe {
        let mut item = libc::CMSG_FIRSTHDR(&message);
        while !item.is_null() {
            if (*item).cmsg_level == libc::SOL_SOCKET && (*item).cmsg_type == libc::SCM_RIGHTS {
                let count = ((*item).cmsg_len - libc::CMSG_LEN(0) as usize) / size_of::<RawFd>();
                let data = libc::CMSG_DATA(item).cast::<RawFd>();
                for index in 0..count {
                    rights.push(OwnedFd::from_raw_fd(*data.add(index)));
                }
            }
            item = libc::CMSG_NXTHDR(&message, item);
        }
    }
    if length != 1 || byte != 1 || message.msg_flags & (libc::MSG_CTRUNC | libc::MSG_TRUNC) != 0
        || rights.len() != 1
    {
        return Err(io::Error::new(io::ErrorKind::InvalidData, "expected one version-1 request FD"));
    }
    Ok(rights.pop().expect("exactly one descriptor"))
}

struct Mapped {
    ptr: NonNull<u8>,
    len: usize,
}

// SAFETY: the only view is read-only and the required seals make the bytes immutable.
unsafe impl Send for Mapped {}

impl Mapped {
    fn new(fd: OwnedFd) -> io::Result<Self> {
        let raw = fd.as_raw_fd();
        // SAFETY: fd is live. Checking seals before the size prevents concurrent truncation.
        let seals = unsafe { libc::fcntl(raw, libc::F_GET_SEALS) };
        if seals < 0 || seals & REQUIRED_SEALS != REQUIRED_SEALS {
            return Err(io::Error::new(io::ErrorKind::InvalidData, "request FD lacks required seals"));
        }
        let mut stat = MaybeUninit::<libc::stat>::uninit();
        // SAFETY: fstat initializes stat on success and the FD is live.
        if unsafe { libc::fstat(raw, stat.as_mut_ptr()) } != 0 {
            return Err(io::Error::last_os_error());
        }
        let stat = unsafe { stat.assume_init() };
        if stat.st_mode & libc::S_IFMT != libc::S_IFREG || stat.st_size <= 0
            || stat.st_size as u64 > MAX_BODY as u64
        {
            return Err(io::Error::new(io::ErrorKind::InvalidData, "invalid request FD size or type"));
        }
        let len = stat.st_size as usize;
        // SAFETY: an immutable, sealed regular file remains valid after closing its FD.
        let address = unsafe { libc::mmap(std::ptr::null_mut(), len, libc::PROT_READ, libc::MAP_SHARED, raw, 0) };
        if address == libc::MAP_FAILED {
            return Err(io::Error::last_os_error());
        }
        let Some(ptr) = NonNull::new(address.cast()) else {
            // SAFETY: mmap returned a mapping but Rust references cannot address page zero.
            unsafe { libc::munmap(address, len) };
            return Err(io::Error::other("request mmap mapped at address zero"));
        };
        Ok(Self { ptr, len })
    }
}

impl AsRef<[u8]> for Mapped {
    fn as_ref(&self) -> &[u8] {
        // SAFETY: the immutable mapping stays live for the lifetime of this borrow.
        unsafe { std::slice::from_raw_parts(self.ptr.as_ptr(), self.len) }
    }
}

impl Drop for Mapped {
    fn drop(&mut self) {
        // SAFETY: this object owns the mapping and no borrow can outlive it.
        unsafe { libc::munmap(self.ptr.as_ptr().cast(), self.len) };
    }
}
