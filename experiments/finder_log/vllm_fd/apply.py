"""Wire the sealed request FD receiver into a clean vLLM v0.29.0 source tree."""

import argparse
from pathlib import Path


def replace_once(text, before, after):
    if text.count(before) != 1:
        raise ValueError(f"unexpected upstream source near {before!r}")
    return text.replace(before, after)


def apply(root):
    server = root / "rust/src/server/src"
    ingress = server / "fd_ingress.rs"
    if ingress.exists():
        raise FileExistsError(ingress)
    lib_file, render_file = server / "lib.rs", server / "render.rs"
    lib = replace_once(lib_file.read_text(), "mod error;\n", "mod error;\n#[cfg(target_os = \"linux\")]\nmod fd_ingress;\n")
    lib = replace_once(lib, "    let app = extend_router(build_router(state.clone()));\n", """    let app = extend_router(build_router(state.clone()));
    #[cfg(target_os = "linux")]
    let fd_ingress = fd_ingress::Ingress::from_env()?;
""")
    lib = replace_once(lib, "    let http_fut = {\n", """    #[cfg(target_os = "linux")]
    let fd_task = fd_ingress.map(|ingress| {
        tokio::spawn(ingress.serve(app.clone(), "/v1/chat/completions", server_shutdown.clone()))
    });
    let http_fut = {
""")
    lib = replace_once(lib, "    http_res.and(grpc_res)?;\n", """    #[cfg(target_os = "linux")]
    if let Some(task) = fd_task {
        task.await.context("request FD receiver failed")?;
    }
    http_res.and(grpc_res)?;
""")
    render = replace_once(render_file.read_text(), """    axum::serve(listener, crate::routes::render::build_router(state))
        .with_graceful_shutdown(shutdown.cancelled_owned())
        .await
        .context("render server failed")
""", """    let app = crate::routes::render::build_router(state);
    let shutdown = shutdown.child_token();
    #[cfg(target_os = "linux")]
    let fd_task = crate::fd_ingress::Ingress::from_env()?.map(|ingress| {
        tokio::spawn(ingress.serve(app.clone(), "/v1/chat/completions/render", shutdown.clone()))
    });
    let result = axum::serve(listener, app)
        .with_graceful_shutdown(shutdown.clone().cancelled_owned())
        .await
        .context("render server failed");
    shutdown.cancel();
    #[cfg(target_os = "linux")]
    if let Some(task) = fd_task {
        task.await.context("request FD receiver failed")?;
    }
    result
""")
    ingress.write_bytes(Path(__file__).with_name(ingress.name).read_bytes())
    lib_file.write_text(lib)
    render_file.write_text(render)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("upstream", type=Path)
    apply(cli.parse_args().upstream)
