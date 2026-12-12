from base64 import b64decode
from contextlib import closing
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

from harness.common import atomic_json, file_hash, read_json
from harness.project import Project
from harness.review import handler_for
from harness.service import dispatch
from harness.shell_artifacts import INDEX, files
from scripts.create_demo import create_demo


def test_review_serves_only_the_bound_shell_picture(tmp_path):
    root = create_demo(tmp_path / "study")
    project = Project(root)
    spec = read_json(root / "demo-shell_annotation.json")
    task_id = spec["tfl_id"]
    preprocessed = dispatch(str(root), "preprocess", {})
    saved = dispatch(str(root), "save-spec", {"tfl_id": task_id, "spec": spec})

    snapshot = project.state / "snapshots" / preprocessed["snapshot"]
    _, picture = files(snapshot, task_id)
    picture.parent.mkdir(parents=True, exist_ok=True)
    png = b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+a8ioAAAAASUVORK5CYII=")
    picture.write_bytes(png)
    atomic_json(snapshot / INDEX, {task_id: {"picture": {
        "status": "available", "sha256": file_hash(picture), "bytes": len(png),
        "width": 1, "height": 1, "mime_type": "image/png",
    }}})

    path = "/review/test-token"
    route = f"{path}/shell/{task_id}.png"
    with ThreadingHTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler) as server:
        origin = f"http://127.0.0.1:{server.server_port}"
        server.RequestHandlerClass = handler_for(project, {task_id: saved["spec_hash"]}, path, origin)
        worker = Thread(target=server.serve_forever)
        worker.start()

        def get(url, headers=None):
            with closing(HTTPConnection("127.0.0.1", server.server_port, timeout=5)) as connection:
                connection.request("GET", url, headers=headers or {})
                response = connection.getresponse()
                return response.status, response.headers, response.read()

        try:
            code, headers, body = get(path)
            assert code == 200
            assert "img-src 'self'" in headers["Content-Security-Policy"]
            assert f'src="{route}"' in body.decode()
            assert str(picture) not in body.decode()
            code, headers, body = get(route)
            assert code == 200 and headers["Content-Type"] == "image/png" and body == png
            assert headers["Cross-Origin-Resource-Policy"] == "same-origin"
            for other in [f"{path}/shell/other.png", f"{path}/shell/../{task_id}.png", route + "?other=1",
                          route.replace("test-token", "wrong-token")]:
                assert get(other)[0] == 404
            assert get(route, {"Host": "foreign.invalid"})[0] == 404

            picture.write_bytes(png[:-1] + bytes([png[-1] ^ 1]))
            assert get(route)[0] == 404
            picture.unlink()
            code, _, body = get(path)
            assert code == 200
            assert "冻结的表壳截图缺失" in body.decode()
            assert f'src="{route}"' not in body.decode()

            picture.write_bytes(png)
            spec["analysis"]["methods"] += " Revised review."
            dispatch(str(root), "save-spec", {"tfl_id": task_id, "spec": spec})
            assert get(route)[0] == 404
            assert "标注已更新" in get(path)[2].decode()
        finally:
            server.shutdown()
            worker.join()
