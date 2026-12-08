"""Start the loopback web app and open the desktop browser once it is ready."""
import argparse
import socket
import threading
import time
import webbrowser

import uvicorn


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--desktop", action="store_true")
    parser.add_argument("--port", type=int)
    args = parser.parse_args()
    if args.port is not None and not 1 <= args.port <= 65535:
        parser.error("--port 必须介于 1 与 65535 之间。")
    with socket.socket() as listener:
        ports = [args.port] if args.port is not None else range(8765, 8775)
        for port in ports:
            try:
                listener.bind(("127.0.0.1", port))
            except OSError:
                if args.port is not None:
                    raise
                continue
            break
        else:
            raise OSError("本机端口 8765–8774 均不可用。")
        listener.listen()
        url = f"http://localhost:{port}/"
        print(f"Video Finder: {url}", flush=True)
        server = uvicorn.Server(uvicorn.Config("web_app:app", host="127.0.0.1", port=port,
                                              loop="asyncio", access_log=False))
        if not args.no_browser:
            def open_when_ready():
                while not server.started and not server.should_exit:
                    time.sleep(0.05)
                if server.started:
                    if args.desktop:
                        from desktop_window import open_window
                        open_window(url)
                    else:
                        webbrowser.open(url)

            threading.Thread(target=open_when_ready, daemon=True).start()
        if args.desktop:
            print("关闭应用窗口后，后台仍运行。退出前请先暂停任务，待保存后在此按 Ctrl+C。", flush=True)
        server.run(sockets=[listener])


if __name__ == "__main__":
    try:
        main()
    except OSError as error:
        raise SystemExit(f"无法启动 Video Finder：{error}") from None
