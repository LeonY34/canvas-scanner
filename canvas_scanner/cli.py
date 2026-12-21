import argparse
import os
import re
import threading
import time
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit

import av
import httpx

from . import notify, video
from .attendance import submit
from .monitor import Monitor, database


def main():
    parser = argparse.ArgumentParser(description="交大直播二维码监控，默认仅预览")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--video", type=Path, help="本地视频，仅预览")
    group.add_argument(
        "--live", action="store_true", help="从 LIVE_URL 读取已获授权的 HTTPS 直播流"
    )
    group.add_argument(
        "--test-notify", action="store_true", help="只发送一条 ntfy 测试消息"
    )
    parser.add_argument("--course", default="", help="预期的数字 courseCode")
    parser.add_argument("--submit", action="store_true", help="启用真实签到，仅限直播")
    parser.add_argument("--api-version", choices=("1", "2"), help="学校签到接口版本")
    parser.add_argument(
        "--notify", action="store_true", help="向自己的 ntfy 服务器推送"
    )
    parser.add_argument("--state", type=Path, default=Path("runtime/events.sqlite3"))
    args = parser.parse_args()
    config = tuple(os.getenv("NTFY_" + k, "") for k in ("URL", "TOPIC", "TOKEN"))
    if args.notify or args.test_notify:
        try:
            notify.validate(*config)
        except ValueError:
            parser.error("请检查 NTFY_URL、NTFY_TOPIC、NTFY_TOKEN")
    if args.test_notify:
        if args.submit:
            parser.error("测试通知不能和签到一起使用")
        with (
            closing(database(":memory:")) as db,
            httpx.Client(trust_env=False) as client,
        ):
            db.execute(
                "INSERT INTO outbox(message) VALUES (?)",
                ("测试通知，未访问直播或签到系统",),
            )
            notify.deliver_one(db, client, config, time.time())
            if db.execute("SELECT 1 FROM outbox").fetchone():
                raise SystemExit("测试消息发送失败")
            print("ntfy 已接收，请在设备上确认")
        return
    if not re.fullmatch("[0-9]+", args.course):
        parser.error("course 必须是数字")
    if args.video and (args.submit or args.notify or not args.video.is_file()):
        parser.error("仅支持本地视频文件，不能提交或推送")
    auth = os.getenv("SJTU_AUTH", "")
    if args.submit and (
        not args.api_version or not re.fullmatch("[ -~]+", auth) or auth != auth.strip()
    ):
        parser.error("提交模式需要 --api-version 和 SJTU_AUTH")
    source = os.getenv("LIVE_URL", "")
    if args.live:
        try:
            url = urlsplit(source)
            if url.scheme != "https" or not url.hostname or url.username is not None:
                raise ValueError()
        except ValueError:
            parser.error("需要 LIVE_URL 指向可信的 HTTPS 直播流")
    if args.live:
        args.state.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (
        closing(database(args.state if args.live else ":memory:")) as db,
        httpx.Client(trust_env=False) as client,
    ):

        def sign(code):
            return submit(client, code, auth, args.api_version)

        monitor = Monitor(db, args.course, sign if args.submit else None, args.notify)
        monitor.recover()
        stop = threading.Event()
        sender = threading.Thread(
            target=notify.worker, args=(args.state, config, stop), daemon=True
        )
        if args.notify:
            sender.start()
        print("真实提交模式" if args.submit else "预览模式，未启用签到", flush=True)
        samples = (
            video.live_frames(source)
            if args.live
            else video.frames(str(args.video), False)
        )
        try:
            for stamp, image in samples:
                if args.notify and not sender.is_alive():
                    raise SystemExit("通知线程已退出，请检查本地数据库")
                texts = video.decode(image) if image is not None else []
                if args.live and time.time() - stamp >= 2:
                    texts = []
                monitor.scan(texts, stamp)
        except KeyboardInterrupt:
            pass
        except (OSError, ValueError, IndexError, av.error.FFmpegError):
            raise SystemExit("视频读取失败，请检查文件或直播源") from None
        finally:
            samples.close()
            monitor.tick(time.time(), stopping=True)
            stop.set()
            if args.notify:
                sender.join(5)


if __name__ == "__main__":
    main()
