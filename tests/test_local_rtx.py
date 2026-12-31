"""Unit tests for LocalRTXClient using a fake local ComfyUI HTTP server."""

import io
import json
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from PIL import Image

from film_engine.config import CostTracker, load_config
from film_engine.local_rtx import LocalRTXClient
from film_engine.pipeline import FilmProject


def _make_sample_png_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (64, 112), (40, 80, 120)).save(buf, format="PNG")
    return buf.getvalue()


def _make_sample_mp4_bytes(tmp_dir: Path) -> bytes:
    mp4 = tmp_dir / "sample.mp4"
    subprocess.run(
        [
            "ffmpeg", "-v", "error", "-y",
            "-f", "lavfi", "-i", "color=c=#111827:s=128x224:r=24:d=1",
            "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo",
            "-t", "1", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
            str(mp4),
        ],
        check=True,
    )
    return mp4.read_bytes()


class TestLocalRTXBackend(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmp.name)
        self.png_bytes = _make_sample_png_bytes()
        self.mp4_bytes = _make_sample_mp4_bytes(self.tmp_path)
        self.queued_workflows = []
        self.uploaded_files = []

        outer = self

        class FakeComfyHandler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0") or "0")
                raw = self.rfile.read(length)
                if self.path.startswith("/upload/image"):
                    outer.uploaded_files.append(self.path)
                    body = json.dumps({"name": "uploaded_ref.png"}).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                elif self.path.startswith("/prompt"):
                    payload = json.loads(raw.decode("utf-8"))
                    outer.queued_workflows.append(payload["prompt"])
                    pid = f"job-{len(outer.queued_workflows)}"
                    body = json.dumps({"prompt_id": pid}).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    self.send_response(404)
                    self.end_headers()

            def do_GET(self):
                parsed = urlparse(self.path)
                if parsed.path.startswith("/history/"):
                    pid = parsed.path.split("/")[-1]
                    idx = int(pid.split("-")[1]) - 1
                    wf = outer.queued_workflows[idx]
                    is_video = any(n.get("class_type") == "VHS_VideoCombine" for n in wf.values())
                    if is_video:
                        outputs = {"10": {"gifs": [{"filename": "shot.mp4", "subfolder": "", "type": "output"}]}}
                    else:
                        outputs = {"7": {"images": [{"filename": "ref.png", "subfolder": "", "type": "output"}]}}
                    body = json.dumps({pid: {"outputs": outputs}}).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                elif parsed.path == "/view":
                    qs = parse_qs(parsed.query)
                    fname = qs.get("filename", [""])[0]
                    data = outer.mp4_bytes if fname.endswith(".mp4") else outer.png_bytes
                    self.send_response(200)
                    self.send_header("Content-Type", "application/octet-stream")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                else:
                    self.send_response(404)
                    self.end_headers()

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), FakeComfyHandler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def test_vram_presets_and_comfyui_image_and_video(self):
        cfg = load_config()
        cfg["generation"]["provider"] = "local_rtx"
        cfg["local_rtx"]["comfyui_url"] = f"http://127.0.0.1:{self.port}"
        cfg["local_rtx"]["poll_interval_seconds"] = 0.05
        cfg["local_rtx"]["vram_tier"] = "12gb"

        tracker = CostTracker(25.0)
        client = LocalRTXClient(cfg, cost_tracker=tracker)
        self.assertIn("5B", client.preset["video_model"])

        img_out = self.tmp_path / "char_chidi.png"
        client.generate_image("Portrait of Chidi", img_out, label="chidi")
        self.assertTrue(img_out.exists())
        self.assertGreater(img_out.stat().st_size, 50)

        vid_out = self.tmp_path / "shot01.mp4"
        client.generate_video(
            prompt='Chidi says: "Not yet, Papa."',
            reference_image_paths=[img_out],
            voice_ids=["leo"],
            duration=4,
            out_path=vid_out,
            label="shot01",
        )
        self.assertTrue(vid_out.exists())
        self.assertGreater(vid_out.stat().st_size, 500)
        self.assertEqual(tracker.spent_usd, 0.0)
        self.assertGreaterEqual(len(self.uploaded_files), 1)
        self.assertGreaterEqual(len(self.queued_workflows), 2)

        # Verify 16gb tier picks Wan 2.2 14B and FilmProject factory switches cleanly
        cfg["local_rtx"]["vram_tier"] = "16gb"
        proj = FilmProject(self.tmp_path / "proj", cfg=cfg)
        c16 = proj.make_client()
        self.assertIsInstance(c16, LocalRTXClient)
        self.assertIn("14B", c16.preset["video_model"])


if __name__ == "__main__":
    unittest.main()
