#!/usr/bin/env python3
# -*- coding: utf-8 -*-
r"""
微信 4.2.1.11 wxhook 客户端工具（依据 开发文档.html）

- 附加/脱离：attach() / detach()，对应开发文档的 wx_attach / wx_detach，
  通过 ctypes 加载 wxhook.dll 调用其导出 SDK。
- 数据通信：命名管道 \\.\pipe\wxhook_4_2_1_11，每条命令以 '\n' 结尾，
  响应是一行 JSON。

管道命令:
  PING
  STATUS
  UNLOAD                    # wx_detach 的底层命令
  SEND_TEXT\t<收件人>\t<base64(正文)>
  SEND_IMAGE\t<收件人>\t<base64(图片路径)>
  SEND_FILE\t<收件人>\t<base64(文件路径)>
  ACCEPT_TRANSFER\t<wxid>\t<transfer_id>\t<transaction_id>\t<invalid_time>
  ACCEPT_FRIEND\t<v3>\t<v4>\t<scene>
  SET_AUTO_TRANSFER <0|1>
  SET_AUTO_FRIEND <0|1>
  POLL <seq> <max>

用法:
  python wx_pipe_tool.py
  python wx_pipe_tool.py filehelper 测试1110000
  python wx_pipe_tool.py filehelper 测试1110000 30
  python wx_pipe_tool.py --no-send 30
"""

import argparse
import base64
import ctypes
import json
import logging
import sqlite3
import sys
import threading
import time
import xml.etree.ElementTree as ElementTree
from ctypes import wintypes
from dev.main_inject import get_dll_path
from dev.message_parser import (
    WeChatMediaResolver,
    parse_message_content,
    prepare_incoming_message,
)

from dev.web_service import WebService

PIPE_NAME = r"\\.\pipe\wxhook_4_2_1_11"

GENERIC_READ = 0x80000000
GENERIC_WRITE = 0x40000000
OPEN_EXISTING = 3
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
ERROR_PIPE_BUSY = 231

k32 = ctypes.WinDLL("kernel32", use_last_error=True)
k32.CreateFileW.argtypes = [
    wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
    wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
]
k32.CreateFileW.restype = wintypes.HANDLE
k32.WaitNamedPipeW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD]
k32.WaitNamedPipeW.restype = wintypes.BOOL
k32.WriteFile.argtypes = [
    wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
    ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p,
]
k32.WriteFile.restype = wintypes.BOOL
k32.ReadFile.argtypes = [
    wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
    ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p,
]
k32.ReadFile.restype = wintypes.BOOL
k32.CloseHandle.argtypes = [wintypes.HANDLE]
k32.CloseHandle.restype = wintypes.BOOL


def open_pipe(retries=25, delay=0.2):
    for _ in range(retries):
        h = k32.CreateFileW(
            PIPE_NAME, GENERIC_READ | GENERIC_WRITE, 0, None,
            OPEN_EXISTING, 0, None,
        )
        if h != INVALID_HANDLE_VALUE:
            return h
        err = ctypes.get_last_error()
        if err == ERROR_PIPE_BUSY:
            k32.WaitNamedPipeW(PIPE_NAME, 1000)
        else:
            time.sleep(delay)
    raise OSError(
        "无法打开管道 %s (err=%d)。" % (PIPE_NAME, ctypes.get_last_error())
        + "请确认微信正在运行且 wxhook.dll 已注入。"
    )


def exchange(line, timeout=5.0):
    """发送一行命令并读取一行响应。"""
    h = open_pipe()
    try:
        payload = (line + "\n").encode("utf-8")
        written = wintypes.DWORD(0)
        if not k32.WriteFile(h, payload, len(payload),
                             ctypes.byref(written), None):
            raise OSError("WriteFile 失败 (err=%d)" % ctypes.get_last_error())

        buf = ctypes.create_string_buffer(65536)
        data = bytearray()
        deadline = time.time() + timeout
        while time.time() < deadline:
            n = wintypes.DWORD(0)
            if not k32.ReadFile(h, buf, len(buf), ctypes.byref(n), None):
                break
            if n.value == 0:
                break
            data += buf.raw[:n.value]
            if b"\n" in data:
                break
        return data.decode("utf-8", "replace").strip()
    finally:
        k32.CloseHandle(h)


# ---------------------------------------------------------------------------
# 开发文档 SDK：附加（注入）/ 脱离（卸载）
# ---------------------------------------------------------------------------
_wxhook_dll = None


def _get_wxhook_dll():
    """按开发文档加载 wxhook.dll（在外部进程中充当 SDK 客户端）。"""
    global _wxhook_dll
    if _wxhook_dll is not None:
        return _wxhook_dll
    dll_path = get_dll_path()
    if not dll_path:
        raise FileNotFoundError("未找到 wxhook.dll，请确认已与程序一起打包")
    _wxhook_dll = ctypes.CDLL(dll_path)
    return _wxhook_dll


def attach():
    """对应开发文档 wx_attach：自动查找 Weixin.exe 并注入自身、连通管道。

    返回码：0 成功；-1 未找到运行中的微信主进程；-2 打开进程失败；
    -3 远程注入失败；-4 注入完成但等待管道响应超时。
    """
    try:
        dll = _get_wxhook_dll()
    except (FileNotFoundError, OSError) as exc:
        print("加载 wxhook.dll 失败:", exc)
        return -1
    dll.wx_attach.restype = ctypes.c_int
    dll.wx_attach.argtypes = []
    return dll.wx_attach()


def detach():
    """对应开发文档 wx_detach：还原 Hook 并停止命名管道服务，微信不掉线。"""
    try:
        dll = _get_wxhook_dll()
    except (FileNotFoundError, OSError) as exc:
        print("加载 wxhook.dll 失败:", exc)
        return -1
    dll.wx_detach.restype = ctypes.c_int
    dll.wx_detach.argtypes = []
    return dll.wx_detach()


def send_text(target, text):
    b64 = base64.b64encode(text.encode("utf-8")).decode("ascii")
    return exchange("SEND_TEXT\t%s\t%s" % (target, b64))


def poll_events(seq, max_events=50):
    return exchange("POLL %d %d" % (seq, max_events))


def send_image(target, image_path):
    """发送本地图片；图片路径按 UTF-8 编码后再 Base64。"""
    b64 = base64.b64encode(image_path.encode("utf-8")).decode("ascii")
    return exchange("SEND_IMAGE\t%s\t%s" % (target, b64))


def send_file(target, file_path):
    """发送本地文件；文件路径按 UTF-8 编码后再 Base64。"""
    b64 = base64.b64encode(file_path.encode("utf-8")).decode("ascii")
    return exchange("SEND_FILE\t%s\t%s" % (target, b64))


def accept_transfer(wxid, transfer_id, transaction_id, invalid_time):
    """主动确认收款，对应 wx_accept_transfer。

    wxid、transfer_id 不能为空；transfer_id、transaction_id、invalid_time
    可从 accept_transfer 事件的 content JSON 中取 transferId、
    transactionId、invalidTime。transaction_id 为 None 时按空字符串发送，
    invalid_time 按 uint32 发送。字段直接以 UTF-8 文本传输，不做 Base64。
    """
    if not wxid or not transfer_id:
        raise ValueError("wxid 和 transfer_id 不能为空")
    if transaction_id is None:
        transaction_id = ""
    invalid_time = int(invalid_time) & 0xFFFFFFFF
    return exchange(
        "ACCEPT_TRANSFER\t%s\t%s\t%s\t%d"
        % (wxid, transfer_id, transaction_id, invalid_time)
    )


def accept_friend(v3, v4, scene=30):
    """主动同意好友请求，对应 wx_accept_friend。

    v3 为 encryptusername，v4 为 ticket，两者按原始 UTF-8 文本发送（不做
    Base64）；scene 与 wx_accept_friend 一致，省略、为 None 或 <=0 时按 30
    发送。
    """
    if not v3 or not v4:
        raise ValueError("v3 和 v4 不能为空")
    if scene is None:
        scene = 30
    scene = int(scene)
    if scene <= 0:
        scene = 30
    return exchange("ACCEPT_FRIEND\t%s\t%s\t%d" % (v3, v4, scene))


def set_auto_accept_transfer(enable):
    """开启/关闭自动收款，对应 wx_set_auto_accept_transfer（非 0 即开启）。"""
    return exchange("SET_AUTO_TRANSFER %d" % (1 if enable else 0))


def set_auto_accept_friend(enable):
    """开启/关闭自动同意好友，对应 wx_set_auto_accept_friend（非 0 即开启）。"""
    return exchange("SET_AUTO_FRIEND %d" % (1 if enable else 0))


def get_status():
    """获取服务端状态 JSON 字符串，对应 wx_get_status 的 STATUS 管道命令。"""
    return exchange("STATUS")


def is_ready():
    """对应 wx_is_ready：1=就绪，0=初始化中，-1=未取到状态。"""
    try:
        status = json.loads(get_status())
    except (OSError, TypeError, ValueError):
        return -1
    if status.get("ready") != 1:
        return 0
    if status.get("sessExec") in (None, "", "0x0"):
        return 0
    return 1


def extract_incoming_content(msg_type, content):
    if not isinstance(content, str):
        return None
    if msg_type == 1:
        return content.strip() or None
    if msg_type != 49 or len(content) > 1024 * 1024:
        return None
    try:
        root = ElementTree.fromstring(content)
    except ElementTree.ParseError:
        return None
    app_message = root.find("appmsg")
    if app_message is None or app_message.findtext("type", "").strip() != "57":
        return None
    title = (app_message.findtext("title") or "").strip()
    reference = app_message.find("refermsg")
    referenced_text = ""
    if reference is not None and reference.findtext("type", "").strip() == "1":
        referenced_text = (reference.findtext("content") or "").strip()
    parts = []
    if referenced_text:
        parts.append("引用消息：" + referenced_text)
    if title:
        parts.append("回复内容：" + title)
    return "\n".join(parts) or None


def _resolve_pending_image(web_service, media_resolver, event):
    parsed = parse_message_content(event["msg_type"], event["raw_content"])
    md5 = (parsed.get("extra") or {}).get("md5")
    if parsed.get("kind") != "image" or not md5:
        return False
    asset = media_resolver.resolve_local_image(
        event["sender"],
        event["recipient"],
        event["event_time"],
        md5,
    )
    if not asset:
        return False
    return web_service.update_received_image(
        event["seq"],
        event["sender"],
        event["recipient"],
        event["event_time"],
        event["raw_content"],
        asset["media_data"],
        asset["media_mime"],
        asset["media_width"],
        asset["media_height"],
    )


def _retry_image_resolution(web_service, media_resolver, event):
    for delay in (0.75, 1.5, 3.0, 6.0):
        time.sleep(delay)
        try:
            if _resolve_pending_image(web_service, media_resolver, event):
                logging.info("图片预览已从微信缓存恢复，事件序号：%s", event["seq"])
                return
        except (OSError, RuntimeError, sqlite3.Error, TypeError, ValueError):
            logging.exception("重试解析图片失败，事件序号：%s", event["seq"])
            return


def _recover_pending_images(web_service, media_resolver):
    for event in web_service.get_pending_image_messages():
        try:
            _resolve_pending_image(web_service, media_resolver, event)
        except (OSError, RuntimeError, sqlite3.Error, TypeError, ValueError):
            logging.exception("恢复历史图片失败，事件序号：%s", event["seq"])


def main():
    ready = is_ready()
    attach_code = 0
    if ready != 1:
        attach_code = attach()
    if attach_code != 0:
        print("wxhook 附加失败（返回码 %d），请确认微信已启动" % attach_code)
        return
    # 按开发文档：附加成功后等待就绪
    ready_deadline = time.time() + 30.0
    while True:
        ready = is_ready()
        if ready == 1:
            break
        if time.time() >= ready_deadline:
            print("wxhook 附加后等待就绪超时")
            break
        time.sleep(0.5)
    web_service = WebService(
        callback=send_text,
        friend_auto_accept_callback=set_auto_accept_friend,
        transfer_auto_accept_callback=set_auto_accept_transfer,
    )
    web_service.start()
    media_resolver = WeChatMediaResolver()
    if web_service.get_pending_image_messages():
        threading.Thread(
            target=_recover_pending_images,
            args=(web_service, media_resolver),
            name="image-cache-recovery",
            daemon=True,
        ).start()
    print("Web 消息中心已启动：http://%s:%d" % (web_service.host, web_service.port))
    # 自动打开浏览器
    import webbrowser
    webbrowser.open("http://%s:%d" % (web_service.host, web_service.port))
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    # ap = argparse.ArgumentParser(description="wxhook 命名管道测试工具")
    # ap.add_argument("target", nargs="?", default="filehelper", help="收件人 wxid")
    # ap.add_argument("text", nargs="?", default="测试1110000", help="消息正文")
    # ap.add_argument("duration", nargs="?", type=float, default=30.0,
    #                 help="轮询秒数（0=一直轮询）")
    # ap.add_argument("--no-send", action="store_true", help="只轮询不发送")
    # args = ap.parse_args()

    print("== 1. PING ==")
    print(exchange("PING"))

    print("== 2. STATUS ==")
    print(exchange("STATUS"))

    # if not args.no_send:
    #     print("== 3. SEND_TEXT ==")
    #     print("target=%s text=%s" % (args.target, args.text))
    #     print(send_text(args.target, args.text))


    self_wxid = ""


    print("== 4. 轮询事件（一直运行）==")
    seq = 0
    while True:
        try:
            raw = poll_events(seq, 50)
        except OSError:
            time.sleep(0.5)
            continue
        if not raw:
            time.sleep(0.3)
            continue
        try:
            obj = json.loads(raw)
        except Exception:
            time.sleep(0.3)
            continue
        for ev in (obj.get("events") or []):
            # if ev.get('from') == '' and ev.get('to') == 'filehelper':
            if (
                ev.get("type") == "incoming"
                and ev.get('from') != ''
                and self_wxid == ""
                and ev.get('to') not in ('', 'filehelper')
            ):
                self_wxid = ev.get("to")
            if (
                ev.get("type") == "incoming"
                and ev.get("from") != ""
                and ev.get("from") != self_wxid
                and ev.get("msgType") != 3  # 图片
                and ev.get("msgType") != 34  # 语音
                and ev.get("msgType") != 43  # 视频
            ):
                print("EVENT:", json.dumps(ev, ensure_ascii=False))
                event_seq = ev.get("seq")  # 事件序列
                sender = ev.get("from")  # 发送者
                recipient = ev.get("to")  # 接收者
                msg_type = ev.get("msgType")  # 消息类型
                event_time = ev.get("time")  # 事件时间
                try:
                    parsed = prepare_incoming_message(
                        ev, self_wxid=self_wxid, resolver=media_resolver
                    )
                except Exception as exc:
                    print("解析消息失败:", exc)
                    raw_content = ev.get("content")
                    parsed = {
                        "kind": "other",
                        "content": (
                            raw_content if isinstance(raw_content, str)
                            and raw_content.strip() else "[消息]"
                        ),
                        "raw_content": raw_content,
                        "extra": {},
                    }
                content = parsed.get("content")
                if not isinstance(content, str) or not content.strip():
                    content = "[消息]"
                if not web_service.has_received_event(
                    event_seq, sender, recipient, event_time, content,
                    raw_content=parsed.get("raw_content"),
                ):
                    web_service.receive_data(
                        event_seq,
                        sender,
                        recipient,
                        msg_type,
                        event_time,
                        content,
                        kind=parsed.get("kind", "text"),
                        raw_content=parsed.get("raw_content"),
                        extra=parsed.get("extra"),
                        media_data=parsed.get("media_data"),
                        media_mime=parsed.get("media_mime"),
                        media_width=parsed.get("media_width"),
                        media_height=parsed.get("media_height"),
                    )
                    if (
                        parsed.get("kind") == "image"
                        and not parsed.get("media_data")
                    ):
                        pending_image = {
                            "seq": event_seq,
                            "sender": sender,
                            "recipient": recipient,
                            "event_time": event_time,
                            "msg_type": msg_type,
                            "raw_content": parsed.get("raw_content"),
                        }
                        threading.Thread(
                            target=_retry_image_resolution,
                            args=(web_service, media_resolver, pending_image),
                            name="image-cache-retry",
                            daemon=True,
                        ).start()
                print("自己的 wxid:", self_wxid)
            s = ev.get("seq")
            if isinstance(s, int) and s > seq:
                seq = s
        time.sleep(0.3)
    

if __name__ == "__main__":
    main()
