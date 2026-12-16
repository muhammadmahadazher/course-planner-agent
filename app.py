"""hugging face spaces entrypoint (runs the fastapi app on port 7860)."""

from __future__ import annotations

import inspect
import os

import uvicorn

# enable isolated per-visitor sessions, writable temp storage, and disable gradio ssr
# so gradio does not grab port 7860 before uvicorn binds it
os.environ.setdefault("MULTI_USER_SESSIONS", "true")
os.environ.setdefault("RUNTIME_DATA_DIR", "/tmp/course_planner_runtime")
os.environ["GRADIO_SSR_MODE"] = "false"

from gui.server import app

# register a minimal hidden gradio + @spaces.GPU hook when running on zerogpu spaces
try:
    import gradio as gr

    try:
        import spaces

        @spaces.GPU(duration=1)
        def _space_noop(x: str = "") -> str:
            return x
    except Exception:
        def _space_noop(x: str = "") -> str:
            return x

    with gr.Blocks(title="Course Planner AI Agent") as _hf_hook:
        _in = gr.Textbox(visible=False)
        _out = gr.Textbox(visible=False)
        _in.submit(_space_noop, inputs=_in, outputs=_out)

    mount_kwargs = {"path": "/_gradio"}
    if "ssr_mode" in inspect.signature(gr.mount_gradio_app).parameters:
        mount_kwargs["ssr_mode"] = False
    app = gr.mount_gradio_app(app, _hf_hook, **mount_kwargs)
except Exception as exc:
    print(f"Optional Gradio/ZeroGPU mount skipped: {exc}", flush=True)


if __name__ == "__main__":
    port = int(os.environ.get("GRADIO_SERVER_PORT") or os.environ.get("PORT") or "7860")
    uvicorn.run(
        app,
        host="0.0.0.0",
        port=port,
        proxy_headers=True,
        forwarded_allow_ips="*",
    )
