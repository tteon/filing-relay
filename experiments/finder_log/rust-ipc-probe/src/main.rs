//! Linux CPU qualification. This consumer is a probe process, not vLLM.
use std::env;
use std::ffi::CString;
use std::fs::File;
use std::io::{self, Read, Write};
use std::mem::{size_of, zeroed};
use std::os::fd::{AsRawFd, FromRawFd, OwnedFd, RawFd};
use std::os::unix::fs::MetadataExt;
use std::os::unix::net::{UnixListener, UnixStream};
use std::process::Command;

const SEALS: i32 = libc::F_SEAL_WRITE | libc::F_SEAL_GROW | libc::F_SEAL_SHRINK | libc::F_SEAL_SEAL;

fn marker(stream: &UnixStream, fd: Option<RawFd>, value: u8) -> io::Result<(u8, Option<OwnedFd>)> {
    let sending = value != 0;
    let mut data = value;
    let mut iov = libc::iovec { iov_base: (&mut data as *mut u8).cast(), iov_len: 1 };
    // An array of usize provides cmsghdr alignment and space for one descriptor.
    let mut storage = [0usize; 8];
    unsafe {
        let mut msg: libc::msghdr = zeroed();
        msg.msg_iov = &mut iov;
        msg.msg_iovlen = 1;
        if fd.is_some() || !sending {
            msg.msg_control = storage.as_mut_ptr().cast();
            msg.msg_controllen = libc::CMSG_SPACE(size_of::<RawFd>() as u32) as usize;
        }
        if let Some(raw) = fd {
            let cmsg = libc::CMSG_FIRSTHDR(&msg);
            (*cmsg).cmsg_level = libc::SOL_SOCKET;
            (*cmsg).cmsg_type = libc::SCM_RIGHTS;
            (*cmsg).cmsg_len = libc::CMSG_LEN(size_of::<RawFd>() as u32) as usize;
            libc::CMSG_DATA(cmsg).cast::<RawFd>().write(raw);
        }
        let count = if sending {
            libc::sendmsg(stream.as_raw_fd(), &msg, libc::MSG_NOSIGNAL)
        } else {
            libc::recvmsg(stream.as_raw_fd(), &mut msg, libc::MSG_CMSG_CLOEXEC)
        };
        if count != 1 {
            return Err(if count < 0 { io::Error::last_os_error() }
                       else { io::Error::new(io::ErrorKind::UnexpectedEof, "missing marker") });
        }
        let cmsg = libc::CMSG_FIRSTHDR(&msg);
        let received = if !sending && !cmsg.is_null()
            && (*cmsg).cmsg_level == libc::SOL_SOCKET && (*cmsg).cmsg_type == libc::SCM_RIGHTS
            && (*cmsg).cmsg_len == libc::CMSG_LEN(size_of::<RawFd>() as u32) as usize {
            Some(OwnedFd::from_raw_fd(libc::CMSG_DATA(cmsg).cast::<RawFd>().read()))
        } else { None };
        if msg.msg_flags & libc::MSG_CTRUNC != 0 {
            return Err(io::Error::new(io::ErrorKind::InvalidData,"truncated descriptor"));
        }
        Ok((data, received))
    }
}

fn checksum(bytes: &[u8]) -> u64 {
    bytes.iter().fold(14695981039346656037_u64, |acc, &b| (acc ^ u64::from(b)).wrapping_mul(1099511628211))
}

fn create_file(bytes: &[u8]) -> io::Result<File> {
    let name = CString::new("filing-relay-ipc-probe").unwrap();
    let raw = unsafe { libc::memfd_create(name.as_ptr(), libc::MFD_CLOEXEC | libc::MFD_ALLOW_SEALING) };
    if raw < 0 { return Err(io::Error::last_os_error()); }
    let mut file = unsafe { File::from_raw_fd(raw) };
    file.write_all(bytes)?;
    if unsafe { libc::fcntl(file.as_raw_fd(), libc::F_ADD_SEALS, SEALS) } != 0 {
        return Err(io::Error::last_os_error());
    }
    Ok(file)
}

fn receive(path: &str) -> io::Result<()> {
    let mut stream = UnixStream::connect(path)?;
    let (kind, descriptor) = marker(&stream, None, 0)?;
    let mut header = [0; 8];
    stream.read_exact(&mut header)?;
    let len = u64::from_le_bytes(header) as usize;
    assert!(len > 0 && len <= 8 * 1024 * 1024);
    let (hash, inode) = match (kind, descriptor) {
        (b'F', Some(fd)) => {
            let file = File::from(fd);
            let metadata = file.metadata()?;
            assert_eq!(metadata.len(), len as u64);
            assert_eq!(unsafe { libc::fcntl(file.as_raw_fd(), libc::F_GET_SEALS) }, SEALS);
            let ptr = unsafe { libc::mmap(std::ptr::null_mut(), len, libc::PROT_READ,
                                              libc::MAP_SHARED, file.as_raw_fd(), 0) };
            if ptr == libc::MAP_FAILED { return Err(io::Error::last_os_error()); }
            let value = checksum(unsafe { std::slice::from_raw_parts(ptr.cast::<u8>(), len) });
            if unsafe { libc::munmap(ptr, len) } != 0 { return Err(io::Error::last_os_error()); }
            (value, metadata.ino())
        }
        (b'C', None) => {
            let mut bytes = vec![0; len];
            stream.read_exact(&mut bytes)?;
            (checksum(&bytes), 0)
        }
        _ => return Err(io::Error::new(io::ErrorKind::InvalidData,"invalid IPC frame")),
    };
    stream.write_all(&hash.to_le_bytes())?;
    stream.write_all(&inode.to_le_bytes())
}

fn main() -> io::Result<()> {
    let args: Vec<_> = env::args().collect();
    if args.get(1).map(String::as_str) == Some("--receive") {
        return receive(&args[2]);
    }
    let directory = &args[1];
    for len in [2048, 256 * 1024, 1024 * 1024] {
        let bytes: Vec<u8> = (0..len).map(|i| (i % 251) as u8).collect();
        let file = create_file(&bytes)?;
        for fd_mode in [false, true] {
            let socket = format!("{directory}/probe-{len}-{fd_mode}.sock");
            let server = UnixListener::bind(&socket)?;
            let mut child = Command::new(env::current_exe()?).arg("--receive").arg(&socket).spawn()?;
            let (mut stream, _) = server.accept()?;
            marker(&stream, fd_mode.then(|| file.as_raw_fd()), if fd_mode {b'F'} else {b'C'})?;
            stream.write_all(&(len as u64).to_le_bytes())?;
            if !fd_mode { stream.write_all(&bytes)?; }
            let mut response = [0; 16];
            stream.read_exact(&mut response)?;
            assert!(child.wait()?.success());
            assert_eq!(u64::from_le_bytes(response[..8].try_into().unwrap()), checksum(&bytes));
            assert_eq!(u64::from_le_bytes(response[8..].try_into().unwrap()),
                       if fd_mode { file.metadata()?.ino() } else {0});
            std::fs::remove_file(socket)?;
            println!("len={len} fd={fd_mode} copy_payload_bytes={} match=true", if fd_mode {0} else {len});
        }
    }
    Ok(())
}
