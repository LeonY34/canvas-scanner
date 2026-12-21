import json
import sys
from contextlib import closing

import av
import httpx
import pytest
import qrcode
from PIL import Image

from canvas_scanner import cli, notify, video
from canvas_scanner.attendance import Result, parse, submit
from canvas_scanner.monitor import Monitor, database

QR = "https://mlearning.sjtu.edu.cn/lms/mobile2/forscan/?courseCode=42&rollCallToken=secret-one&signHistoryId=abc"
SURVEY = "https://example.org/survey?private=1"
CONFIG = ("https://notify.example.test", "classroom", "tk_example")


@pytest.fixture
def db():
    with closing(database(":memory:")) as connection:
        yield connection


def messages(db):
    return [m for (m,) in db.execute("SELECT message FROM outbox")]


@pytest.mark.parametrize(
    "other",
    [
        "plain text",
        SURVEY,
        QR.replace("42", "43"),
        QR + "&courseCode=42",
        QR.replace("https:", "http:"),
        QR.replace(".cn/", ".cn.other/"),
        QR.replace("secret-one", ""),
        QR.replace("secret-one", "%2F"),
        QR + "#extra",
        "https://[",
        QR.replace("abc", ".."),
        QR.replace("42", "42%00"),
    ],
)
def test_other_never_submits(db, other):
    watcher = Monitor(db, "42", lambda _: pytest.fail("submitted"), True)
    for stamp in range(60):
        watcher.scan([other, other], stamp)
    assert len(messages(db)) == 1 and "其他二维码" in messages(db)[0]
    assert other not in messages(db)[0]
    watcher.scan([other], 60)
    assert len(messages(db)) == 2


@pytest.mark.parametrize("last", [Result.OK, Result.RETRY])
def test_three_attempts_then_one_alert(db, last):
    attempts = []

    def sign(code):
        attempts.append(code)
        return last if len(attempts) == 3 else Result.RETRY

    watcher = Monitor(db, "42", sign, True)
    for stamp in [0, 0.1, 1, 1.1]:
        watcher.scan([QR], stamp)
        assert not messages(db)
    for stamp in [2, 3, 20]:
        watcher.scan([QR.replace("one", "two")], stamp)
    assert len(attempts) == 3
    assert len(messages(db)) == 1 and "3" in messages(db)[0]
    assert ("成功" if last == Result.OK else "失败") in messages(db)[0]
    assert "secret" not in str(list(db.iterdump()))


def test_expiry_waits_for_new_code(db):
    attempts = []

    def sign(code):
        attempts.append(code.token)
        return Result.EXPIRED if len(attempts) == 1 else Result.OK

    watcher = Monitor(db, "42", sign, True)
    watcher.scan([QR], 0)
    watcher.scan([QR], 1)
    assert not messages(db)
    watcher.scan([QR.replace("one", "two")], 2)
    assert attempts == ["secret-one", "secret-two"]
    assert len(messages(db)) == 1 and "成功" in messages(db)[0]


def test_expiry_without_next_frame(db):
    watcher = Monitor(db, "42", lambda _: Result.EXPIRED, True)
    watcher.scan([QR], 0)
    watcher.tick(9)
    assert "手动处理" in messages(db)[0]


def test_uncertain_or_restart(db):
    def crash(code):
        raise RuntimeError

    with pytest.raises(RuntimeError):
        Monitor(db, "42", crash, True).scan([QR], 0)
    again = Monitor(db, "42", lambda _: pytest.fail(), True)
    again.recover()
    again.scan([QR], 20)
    assert len(messages(db)) == 1 and "中断" in messages(db)[0]


@pytest.mark.parametrize(
    "response,expected",
    [
        (httpx.ConnectTimeout("unreachable"), Result.RETRY),
        (httpx.ReadTimeout("lost receipt"), Result.UNKNOWN),
        (httpx.Response(302, headers={"Location": SURVEY}), Result.MANUAL),
        (
            httpx.Response(200, json={"resultCode": 200, "body": {"status": "NORMAL"}}),
            Result.OK,
        ),
        (
            httpx.Response(
                200, json={"resultCode": 200, "body": {"status": "EXPIRED"}}
            ),
            Result.EXPIRED,
        ),
        (
            httpx.Response(
                200,
                json={
                    "resultCode": 200,
                    "body": {"status": "NORMAL"},
                    "resultMessage": "需要定位",
                },
            ),
            Result.MANUAL,
        ),
        (httpx.Response(200, text="<html>Login</html>"), Result.UNKNOWN),
        (httpx.Response(200, json={"resultCode": 200}), Result.UNKNOWN),
        (httpx.Response(500), Result.UNKNOWN),
    ],
)
def test_http(response, expected):
    def handle(req):
        assert req.url.host == "mlearning.sjtu.edu.cn"
        assert req.headers["Authorization"] == "test"
        if isinstance(response, Exception):
            raise response
        return response

    with httpx.Client(transport=httpx.MockTransport(handle)) as c:
        assert submit(c, parse(QR, "42"), "test", "1") == expected


def test_notification_failed_then_retried_independently(db):
    submitted = []
    monitor = Monitor(db, "42", lambda code: submitted.append(code) or Result.OK, True)
    monitor.scan([QR], 0)
    replies = iter([httpx.Response(502), httpx.Response(200, json={"id": "ack"})])

    def receive(request):
        assert "成功" in json.loads(request.content)["message"]
        assert b"secret" not in request.content
        return next(replies)

    with httpx.Client(transport=httpx.MockTransport(receive)) as c:
        assert notify.deliver_one(db, c, CONFIG, 0)
        monitor.scan([QR], 4)
        assert len(messages(db)) == 1
        assert notify.deliver_one(db, c, CONFIG, 4)
        assert not messages(db)
        assert len(submitted) == 1


def test_video_to_notifications(db, tmp_path, capsys, monkeypatch):
    path = tmp_path / "sample.mp4"
    canvas = Image.new("RGB", (1280, 720), "white")
    for x, content in [(20, QR), (760, SURVEY)]:
        canvas.paste(
            qrcode.make(content, box_size=8).get_image().convert("RGB"), (x, 40)
        )
    with av.open(str(path), "w") as output:
        stream = output.add_stream("mpeg4", rate=4)
        stream.cctx.width, stream.cctx.height = canvas.size
        stream.cctx.pix_fmt = "yuv420p"
        for _ in range(10):
            output.mux(stream.encode(av.VideoFrame.from_image(canvas)))
        output.mux(stream.encode())
    watcher = Monitor(db, "42", lambda code: Result.OK, True)
    for now, frame in video.frames(str(path), False):
        watcher.scan(video.decode(frame), now)
    assert len(messages(db)) == 2
    assert any("成功" in m for m in messages(db))
    assert any("其他二维码" in m for m in messages(db))
    capsys.readouterr()
    monkeypatch.setattr(
        sys, "argv", ["canvas-scanner", "--course", "42", "--video", str(path)]
    )
    cli.main()
    output = capsys.readouterr().out
    assert "未提交" in output and "其他二维码" in output and "secret" not in output
    sys.argv.append("--submit")
    with pytest.raises(SystemExit):
        cli.main()


def test_ntfy_local_roundtrip(monkeypatch, capsys):
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    received = []

    class Receiver(BaseHTTPRequestHandler):
        def do_POST(self):
            received.append(
                (
                    self.headers["Authorization"],
                    json.loads(self.rfile.read(int(self.headers["Content-Length"]))),
                )
            )
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"id":"sample"}')

    with HTTPServer(("127.0.0.1", 0), Receiver) as server:
        server.timeout = 3
        thread = threading.Thread(target=server.handle_request)
        thread.start()
        monkeypatch.setenv("NTFY_URL", f"http://127.0.0.1:{server.server_port}")
        monkeypatch.setenv("NTFY_TOPIC", CONFIG[1])
        monkeypatch.setenv("NTFY_TOKEN", CONFIG[2])
        monkeypatch.setattr(sys, "argv", ["canvas-scanner", "--test-notify"])
        cli.main()
        thread.join()
    assert received[0][0] == "Bearer tk_example"
    assert received[0][1]["topic"] == CONFIG[1]
    assert "已接收" in capsys.readouterr().out


def test_expired_rotation_does_not_reuse_old_tokens(db):
    attempts = []
    watcher = Monitor(
        db, "42", lambda c: attempts.append(c.token) or Result.EXPIRED, True
    )
    for stamp, token in enumerate(["one", "two", "one", "two", "three", "four"]):
        watcher.scan([QR.replace("one", token)], stamp)
    assert attempts == ["secret-one", "secret-two", "secret-three"]
    assert len(messages(db)) == 1 and "3 次" in messages(db)[0]


def test_lost_response_alert_immediately(db):
    watcher = Monitor(db, "42", lambda c: Result.UNKNOWN, True)
    for now in range(10):
        watcher.scan([QR], now)
        assert len(messages(db)) == 1 and "核对" in messages(db)[0]


def test_preview_timers_are_independent(db):
    watcher = Monitor(db, "42", None, True)
    changed = QR.replace("secret-one", "secret-two")
    for stamp, urls, count in [
        (0, [QR, QR], 1),
        (1, [QR, changed], 2),
        (59.99, [QR, changed], 2),
        (60, [QR, changed], 3),
        (61, [changed], 4),
        (120, [], 4),
        (121, [QR], 5),
    ]:
        watcher.scan(urls, stamp)
        assert len(messages(db)) == count
    a, b, c, d, e = messages(db)
    assert a == c == e and b == d and a != b
    assert "mlearning.sjtu.edu.cn/lms/mobile2/forscan" in a
    assert "secret" not in str(list(db.iterdump()))


def test_summary_hides_private_parts(db):
    watcher = Monitor(db, "42", None, True)
    watcher.scan(
        ["https://user:secret@forms.example.org/survey/secret?key=secret#secret"], 0
    )
    assert "forms.example.org/survey/…" in messages(db)[0]
    assert "secret" not in str(list(db.iterdump()))
