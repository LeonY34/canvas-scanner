"""Sample local recordings deterministically or keep only the newest live frame."""

import logging
import queue
import threading
import time

import av
import zxingcpp

# FFmpeg errors can contain private playback links and query strings.
logging.getLogger("libav").setLevel(logging.CRITICAL + 1)


def decode(image):
    return [
        r.text
        for r in zxingcpp.read_barcodes(image, formats=zxingcpp.BarcodeFormat.QRCode)
        if r.valid
    ]


def frames(source, live):
    options = (
        {"protocol_whitelist": "http,https,tcp,tls,crypto", "tls_verify": "1"}
        if live
        else {"protocol_whitelist": "file"}
    )
    with av.open(source, options=options, timeout=(8, 6)) as clip:
        stream = clip.streams.video[0]
        stream.cctx.thread_count = 2
        last = None
        for frame in clip.decode(stream):
            now = time.time() if live else frame.time
            if now is None:
                now = (last or 0) + 0.5
            if last is not None and 0 <= now - last < 0.48:
                continue
            last = now
            yield now, frame.to_image().convert("L")


def live_frames(source):
    latest = queue.Queue(maxsize=1)
    stop = threading.Event()

    def read():
        while not stop.is_set():
            try:
                for item in frames(source, True):
                    if stop.is_set():
                        return
                    try:
                        latest.get_nowait()
                    except queue.Empty:
                        pass
                    latest.put_nowait(item)
            except (OSError, ValueError, IndexError, av.error.FFmpegError):
                pass
            if not stop.is_set():
                print("直播读取中断，3 秒后重连", flush=True)
                stop.wait(3)

    thread = threading.Thread(target=read, daemon=True)
    thread.start()
    try:
        while thread.is_alive():
            try:
                stamp, image = latest.get(timeout=0.5)
            except queue.Empty:
                yield time.time(), None
                continue
            if time.time() - stamp < 2:
                yield stamp, image
        raise RuntimeError("采集线程已退出")
    finally:
        stop.set()
