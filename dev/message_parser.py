# -*- coding: utf-8 -*-
"""把 wxhook 推送的原始消息事件解析成 Web 端可展示、可入库的数据。

解析后的统一字段：
  kind          归一化后的消息类型（text / image / emoji / file / ...）
  content       纯文本展示内容，同时用于会话列表预览和 AI 上下文
  raw_content   原始事件内容（图片/表情的 XML 等）
  extra         附加的结构化信息（引用的原消息、链接地址、文件大小等）
  media_data    已下载/解密好的图片字节（bytes），没有则为 None
  media_mime    图片 MIME 类型
  media_width   图片宽度
  media_height  图片高度

图片消息在 wxhook 的原生事件里只有加密的 CDN 描述，Web 端不能直接显示。
本模块会从本机微信的图片缓存里按消息 md5 找到 .dat 文件，解密（V2 格式：
前 1024 字节 AES-128-ECB + 其余单字节 XOR）后交给 WebService 保存、展示。
表情包消息的 XML 里带有明文 CDN 地址（cdnurl），直接下载即可得到图片。
"""

import ctypes
import hashlib
import html
import os
import re
import struct
import xml.etree.ElementTree as ElementTree
from ctypes import wintypes
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import Request, urlopen


_MAX_REMOTE_MEDIA_BYTES = 16 * 1024 * 1024
_MAX_LOCAL_MEDIA_BYTES = 32 * 1024 * 1024
_IMAGE_MIMES = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/gif": ".gif",
    "image/webp": ".webp",
    "image/bmp": ".bmp",
}
_MD5_RE = re.compile(r"^[0-9a-f]{32}$")
_KVCOMM_CODE_RE = re.compile(r"^key_(\d+)_")


def _to_int(value, default=None):
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


def _local_name(tag):
    if not isinstance(tag, str):
        return ""
    return tag.rsplit("}", 1)[-1].lower()


def _parse_xml(content):
    if not isinstance(content, str):
        return None
    text = content.strip().lstrip("\ufeff")
    if not text:
        return None
    candidates = [text]
    start = text.find("<")
    if start > 0:
        candidates.append(text[start:])
    for candidate in candidates:
        try:
            return ElementTree.fromstring(candidate)
        except ElementTree.ParseError:
            cleaned = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", candidate)
            if cleaned != candidate:
                try:
                    return ElementTree.fromstring(cleaned)
                except ElementTree.ParseError:
                    pass
    return None


def _find_element(root, *names):
    if root is None:
        return None
    wanted = {name.lower() for name in names}
    for element in root.iter():
        if _local_name(element.tag) in wanted:
            return element
    return None


def _child_text(element, name):
    if element is None:
        return ""
    wanted = name.lower()
    for child in list(element):
        if _local_name(child.tag) == wanted:
            return "".join(child.itertext()).strip()
    return ""


def _first_text(root, names):
    if root is None:
        return ""
    wanted = {name.lower() for name in names}
    for element in root.iter():
        if _local_name(element.tag) in wanted:
            text = "".join(element.itertext()).strip()
            if text:
                return text
    return ""


def _raw_tag_text(raw, tag):
    """XML 解析失败时用正则兜底取标签文本。"""
    match = re.search(
        r"<%s(?:\s[^>]*)?>(.*?)</%s>" % (re.escape(tag), re.escape(tag)),
        raw,
        re.S | re.I,
    )
    if not match:
        return ""
    text = match.group(1).strip()
    cdata = re.search(r"^<!\[CDATA\[(.*?)\]\]>$", text, re.S)
    if cdata:
        text = cdata.group(1)
    text = re.sub(r"<[^>]+>", "", text)
    return html.unescape(text).strip()


_ATTR_RE = re.compile(
    r"""([\w:.-]+)\s*=\s*(?:"([^"]*)"|'([^']*)')"""
)


def _raw_tag_attrs(raw, tag):
    match = re.search(r"<%s\b([^>]*)>" % re.escape(tag), raw, re.S | re.I)
    if not match:
        return {}
    attrs = {}
    for item in _ATTR_RE.finditer(match.group(1)):
        value = item.group(2) if item.group(2) is not None else item.group(3)
        attrs[item.group(1).lower()] = html.unescape(value or "").strip()
    return attrs


def _tag_attrs(raw, root, tag):
    if root is not None:
        element = _find_element(root, tag)
        if element is not None:
            return {
                str(key).lower(): str(value).strip()
                for key, value in element.attrib.items()
            }
    return _raw_tag_attrs(raw, tag)


def _plain_xml_text(raw):
    root = _parse_xml(raw)
    if root is not None:
        text = " ".join(
            part.strip() for part in root.itertext() if part and part.strip()
        )
    else:
        text = re.sub(r"<!\[CDATA\[(.*?)\]\]>", r"\1", raw, flags=re.S)
        text = re.sub(r"<[^>]+>", " ", text)
        text = html.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def _safe_http_url(value):
    if not isinstance(value, str):
        return ""
    value = value.strip()
    if value.startswith("//"):
        value = "https:" + value
    try:
        parsed = urlsplit(value)
    except ValueError:
        return ""
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        return ""
    return value


def _image_mime(data):
    if not isinstance(data, (bytes, bytearray)):
        return None
    data = bytes(data)
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[:2] == b"BM":
        return "image/bmp"
    return None


def _image_dimensions(data, mime):
    try:
        if mime == "image/png" and len(data) >= 24:
            return struct.unpack(">II", data[16:24])
        if mime == "image/gif" and len(data) >= 10:
            return struct.unpack("<HH", data[6:10])
        if mime == "image/bmp" and len(data) >= 26:
            width = struct.unpack_from("<i", data, 18)[0]
            height = struct.unpack_from("<i", data, 22)[0]
            return abs(width), abs(height)
        if mime == "image/webp" and len(data) >= 30 and data[12:16] == b"VP8X":
            width = int.from_bytes(data[24:27], "little") + 1
            height = int.from_bytes(data[27:30], "little") + 1
            return width, height
        if mime == "image/jpeg":
            index = 2
            while index + 9 < len(data):
                if data[index] != 0xFF:
                    index += 1
                    continue
                marker = data[index + 1]
                if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7:
                    index += 2
                    continue
                segment_length = struct.unpack_from(">H", data, index + 2)[0]
                if marker in (
                    0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
                    0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF,
                ):
                    height, width = struct.unpack_from(">HH", data, index + 5)
                    return width, height
                if segment_length < 2:
                    break
                index += 2 + segment_length
    except (struct.error, IndexError):
        pass
    return None, None


def _format_duration(seconds):
    seconds = float(seconds)
    if seconds >= 60:
        minutes = int(seconds // 60)
        rest = int(round(seconds % 60))
        return "%d分%d秒" % (minutes, rest)
    if seconds == int(seconds):
        return "%d秒" % int(seconds)
    return "%.1f秒" % seconds


def _result(kind, content, raw, extra=None, media_spec=None):
    return {
        "kind": kind,
        "content": content,
        "raw_content": raw,
        "extra": extra or {},
        "media_spec": media_spec,
    }


def _parse_app_message(raw):
    root = _parse_xml(raw)
    app = _find_element(root, "appmsg") if root is not None else None
    scope = app if app is not None else root

    def direct(name):
        text = _child_text(scope, name)
        if text:
            return text
        if root is not None:
            text = _first_text(root, (name,))
            if text:
                return text
        return _raw_tag_text(raw, name)

    def anywhere(name):
        if root is not None:
            text = _first_text(root, (name,))
            if text:
                return text
        return _raw_tag_text(raw, name)

    title = direct("title")
    description = direct("des")
    url = direct("url")
    source = direct("sourcedisplayname")
    app_type = _to_int(direct("type"))
    extra = {"app_type": app_type} if app_type is not None else {}
    if title:
        extra["title"] = title
    if description:
        extra["description"] = description
    safe_url = _safe_http_url(url)
    if safe_url:
        extra["url"] = safe_url
    if source:
        extra["source"] = source

    if app_type == 57:
        reference = _find_element(app, "refermsg") if app is not None else None
        ref_type = _to_int(_child_text(reference, "type"))
        ref_content = _child_text(reference, "content").strip()
        ref_sender = _child_text(reference, "fromusr").strip()
        ref_display = _child_text(reference, "displayname").strip()
        if ref_type == 1:
            referenced_text = ref_content
        elif ref_type == 3:
            referenced_text = "[图片]"
        elif ref_type == 34:
            referenced_text = "[语音]"
        elif ref_type == 43:
            referenced_text = "[视频]"
        elif ref_type in (47, 11000):
            referenced_text = "[表情包]"
        else:
            referenced_text = ref_content if ref_type not in (49,) else ""
        parts = []
        if referenced_text:
            parts.append("引用消息：" + referenced_text)
        if title:
            parts.append("回复内容：" + title)
        content = "\n".join(parts) or "[引用消息]"
        extra["quote"] = {
            "reply_text": title,
            "reference_text": referenced_text,
            "reference_type": ref_type,
            "reference_sender": ref_sender,
            "reference_display_name": ref_display,
        }
        return _result("quote", content, raw, extra)

    if app_type == 6:
        file_name = title or description or "未命名文件"
        file_size = _to_int(anywhere("totallen"))
        file_ext = anywhere("fileext")
        extra["file_name"] = file_name
        if file_size is not None:
            extra["file_size"] = file_size
        if file_ext:
            extra["file_ext"] = file_ext
        return _result("file", "[文件] " + file_name, raw, extra)

    if app_type == 5:
        label = title or description or "链接"
        return _result("link", "[链接] " + label, raw, extra)

    if app_type in (33, 36):
        label = title or description or source or "小程序"
        return _result("miniprogram", "[小程序] " + label, raw, extra)

    if app_type == 3:
        label = title or description or "音乐"
        return _result("music", "[音乐] " + label, raw, extra)

    if app_type == 4:
        label = title or description or "视频"
        return _result("video", "[视频] " + label, raw, extra)

    if app_type == 19:
        label = title or "聊天记录"
        return _result("chat_record", "[聊天记录] " + label, raw, extra)

    if app_type == 2000:
        amount = anywhere("feedesc")
        memo = anywhere("pay_memo")
        transfer_id = anywhere("transferid")
        transaction_id = anywhere("transcationid") or anywhere("transactionid")
        invalid_time = _to_int(anywhere("invalidtime"))
        if amount:
            extra["amount"] = amount
        if memo:
            extra["memo"] = memo
        if transfer_id:
            extra["transfer_id"] = transfer_id
        if transaction_id:
            extra["transaction_id"] = transaction_id
        if invalid_time is not None:
            extra["invalid_time"] = invalid_time
        label = amount or title or "转账"
        return _result("transfer", "[转账] " + label, raw, extra)

    if app_type == 2001:
        label = title or description or "红包"
        return _result("red_packet", "[红包] " + label, raw, extra)

    if app_type in (51, 62):
        label = title or description or "视频号"
        return _result("app", "[视频号] " + label, raw, extra)

    if app_type == 63:
        label = title or description or "直播"
        return _result("app", "[直播] " + label, raw, extra)

    label = title or description
    if not label:
        label = "应用消息" + ("（type %s）" % app_type if app_type is not None else "")
    return _result("app", "[应用消息] " + label, raw, extra)


def _parse_system_message(raw):
    root = _parse_xml(raw)
    extra = {}
    if root is not None:
        sys_type = ""
        for element in root.iter():
            if _local_name(element.tag) == "sysmsg":
                sys_type = (element.attrib.get("type") or "").strip()
                break
        if sys_type:
            extra["sysmsg_type"] = sys_type
        # 撤回、拍一拍等常用系统消息优先取 replacemsg / patsuffix。
        text = _first_text(root, ("replacemsg",))
        if not text and sys_type == "pat":
            suffix = _first_text(root, ("patsuffix",))
            if suffix:
                text = suffix
        if not text:
            text = _first_text(root, ("template",))
            if text:
                values = {}
                for element in root.iter():
                    name = _local_name(element.tag)
                    value = "".join(element.itertext()).strip()
                    if value and not list(element):
                        values[name] = value
                for key in ("fromusername",):
                    if key in values:
                        values["from"] = values[key]
                for key in ("pattedusername",):
                    if key in values:
                        values["patted"] = values[key]
                text = re.sub(
                    r"\{\{(\w+)\}\}",
                    lambda match: values.get(
                        match.group(1), match.group(0)
                    ),
                    text,
                )
                text = re.sub(r"\{\{[^{}]*\}\}", "", text)
        if not text:
            text = _plain_xml_text(raw)
    else:
        text = _plain_xml_text(raw)
    return _result("system", text or "[系统消息]", raw, extra)


def parse_message_content(msg_type, content):
    """把一条原始 incoming 消息解析成统一结构（不下载/解密图片）。"""
    raw = content if isinstance(content, str) else ""
    msg_type = _to_int(msg_type)
    root = _parse_xml(raw) if raw.lstrip().startswith("<") else None

    if msg_type == 1:
        text = raw.strip()
        return _result("text", text or "[文本消息]", raw)

    if msg_type == 3:
        attrs = _tag_attrs(raw, root, "img")
        md5 = (attrs.get("md5") or "").strip().lower()
        width = _to_int(
            attrs.get("cdnthumbwidth")
            or attrs.get("cdnmidwidth")
            or attrs.get("cdnhdwidth")
        )
        height = _to_int(
            attrs.get("cdnthumbheight")
            or attrs.get("cdnmidheight")
            or attrs.get("cdnhdheight")
        )
        extra = {}
        if width and height:
            extra["width"] = width
            extra["height"] = height
        if md5:
            extra["md5"] = md5
        remote_url = ""
        for name in ("cdnthumburl", "cdnmidimgurl", "cdnbigimgurl"):
            remote_url = _safe_http_url(attrs.get(name) or "")
            if remote_url:
                break
        media_spec = {"provider": "wechat_image", "md5": md5}
        if remote_url:
            media_spec["url"] = remote_url
        return _result("image", "[图片]", raw, extra, media_spec)

    if msg_type in (47, 11000):
        attrs = _tag_attrs(raw, root, "emoji")
        md5 = (attrs.get("md5") or "").strip().lower()
        url = _safe_http_url(
            attrs.get("cdnurl") or attrs.get("cdn_url") or ""
        )
        extra = {}
        if md5:
            extra["md5"] = md5
        media_spec = {
            "provider": "emoji_cdn",
            "md5": md5,
            "url": url,
        }
        return _result("emoji", "[表情包]", raw, extra, media_spec)

    if msg_type == 34:
        attrs = _tag_attrs(raw, root, "voicemsg")
        duration_ms = _to_int(attrs.get("voicelength"))
        extra = {}
        if duration_ms is not None:
            extra["duration_ms"] = duration_ms
        if duration_ms and duration_ms > 0:
            content_text = "[语音] " + _format_duration(duration_ms / 1000.0)
        else:
            content_text = "[语音]"
        return _result("voice", content_text, raw, extra)

    if msg_type == 43:
        attrs = _tag_attrs(raw, root, "videomsg")
        play_length = _to_int(attrs.get("playlength"))
        extra = {}
        if play_length is not None:
            extra["duration"] = play_length
        content_text = "[视频]"
        if play_length and play_length > 0:
            content_text += " " + _format_duration(play_length)
        return _result("video", content_text, raw, extra)

    if msg_type == 42:
        attrs = _tag_attrs(raw, root, "msg")
        nickname = (attrs.get("nickname") or "").strip()
        username = (attrs.get("username") or "").strip()
        extra = {}
        if nickname:
            extra["nickname"] = nickname
        if username:
            extra["username"] = username
        return _result("card", "[名片] " + (nickname or username or "个人名片"), raw, extra)

    if msg_type == 48:
        attrs = _tag_attrs(raw, root, "location")
        place = (attrs.get("poiname") or attrs.get("label") or "").strip()
        extra = {}
        if place:
            extra["place"] = place
        for key in ("x", "y", "scale"):
            if attrs.get(key):
                extra[key] = attrs[key]
        return _result("location", "[位置] " + (place or "位置消息"), raw, extra)

    if msg_type == 37:
        attrs = _tag_attrs(raw, root, "msg")
        if not attrs and root is not None:
            attrs = {
                str(key).lower(): str(value).strip()
                for key, value in root.attrib.items()
            }
        greeting = (attrs.get("content") or "").strip()
        if not greeting and root is not None:
            greeting = _first_text(root, ("content",))
        nickname = (attrs.get("nickname") or "").strip()
        extra = {}
        if greeting:
            extra["request"] = greeting
        if nickname:
            extra["nickname"] = nickname
        scene = _to_int(attrs.get("scene"))
        if scene is not None:
            extra["scene"] = scene
        return _result(
            "friend_request",
            "[好友申请] " + (greeting or "请求添加你为好友"),
            raw,
            extra,
        )

    if msg_type == 49:
        return _parse_app_message(raw)

    if msg_type == 50:
        text = _plain_xml_text(raw) if raw.lstrip().startswith("<") else raw.strip()
        content_text = "[音视频通话]"
        if text and text not in (content_text,):
            content_text += " " + text
        return _result("call", content_text, raw)

    if msg_type in (10000, 10002):
        return _parse_system_message(raw)

    # 未知类型也绝不丢弃：尽量从 XML 中抽出一段可读文字展示。
    if raw.lstrip().startswith("<"):
        text = _first_text(root, ("title", "des", "replacemsg", "template", "content")) if root is not None else ""
        if not text:
            text = _plain_xml_text(raw)
        return _result("other", text or "[消息]", raw)
    text = raw.strip()
    return _result("text" if text else "other", text or "[消息]", raw)


# ---------------------------------------------------------------------------
# 图片/表情包的预处理：本机微信图片缓存解密 + 表情包 CDN 下载
# ---------------------------------------------------------------------------


_bcrypt = None


def _init_bcrypt():
    global _bcrypt
    if _bcrypt is not None:
        return _bcrypt
    bcrypt = ctypes.WinDLL("bcrypt", use_last_error=True)
    status = ctypes.c_long
    bcrypt.BCryptOpenAlgorithmProvider.argtypes = [
        ctypes.POINTER(wintypes.HANDLE), wintypes.LPCWSTR, wintypes.LPCWSTR,
        wintypes.ULONG,
    ]
    bcrypt.BCryptOpenAlgorithmProvider.restype = status
    bcrypt.BCryptSetProperty.argtypes = [
        wintypes.HANDLE, wintypes.LPCWSTR, ctypes.c_void_p, wintypes.ULONG,
        wintypes.ULONG,
    ]
    bcrypt.BCryptSetProperty.restype = status
    bcrypt.BCryptGenerateSymmetricKey.argtypes = [
        wintypes.HANDLE, ctypes.POINTER(wintypes.HANDLE), ctypes.c_void_p,
        wintypes.ULONG, ctypes.c_void_p, wintypes.ULONG, wintypes.ULONG,
    ]
    bcrypt.BCryptGenerateSymmetricKey.restype = status
    bcrypt.BCryptDecrypt.argtypes = [
        wintypes.HANDLE, ctypes.c_void_p, wintypes.ULONG, ctypes.c_void_p,
        ctypes.c_void_p, wintypes.ULONG, ctypes.c_void_p, wintypes.ULONG,
        ctypes.POINTER(wintypes.ULONG), wintypes.ULONG,
    ]
    bcrypt.BCryptDecrypt.restype = status
    bcrypt.BCryptDestroyKey.argtypes = [wintypes.HANDLE]
    bcrypt.BCryptDestroyKey.restype = status
    bcrypt.BCryptCloseAlgorithmProvider.argtypes = [
        wintypes.HANDLE, wintypes.ULONG,
    ]
    bcrypt.BCryptCloseAlgorithmProvider.restype = status
    _bcrypt = bcrypt
    return bcrypt


def _aes128_ecb_decrypt(data, key):
    """Windows CNG（bcrypt）AES-128-ECB 解密，输入长度必须是 16 的倍数。"""
    if len(key) != 16 or len(data) == 0 or len(data) % 16:
        raise ValueError("invalid AES-128-ECB input")
    bcrypt = _init_bcrypt()
    h_alg = wintypes.HANDLE()
    h_key = wintypes.HANDLE()
    status = bcrypt.BCryptOpenAlgorithmProvider(
        ctypes.byref(h_alg), "AES", None, 0
    )
    if status:
        raise OSError("BCryptOpenAlgorithmProvider failed: %#x" % (status & 0xFFFFFFFF))
    try:
        mode = ctypes.create_unicode_buffer("ChainingModeECB")
        status = bcrypt.BCryptSetProperty(
            h_alg, "ChainingMode", ctypes.cast(mode, ctypes.c_void_p),
            ctypes.sizeof(mode), 0,
        )
        if status:
            raise OSError("BCryptSetProperty failed: %#x" % (status & 0xFFFFFFFF))
        status = bcrypt.BCryptGenerateSymmetricKey(
            h_alg, ctypes.byref(h_key), None, 0, key, len(key), 0
        )
        if status:
            raise OSError("BCryptGenerateSymmetricKey failed: %#x" % (status & 0xFFFFFFFF))
        output = ctypes.create_string_buffer(len(data))
        result = wintypes.ULONG()
        status = bcrypt.BCryptDecrypt(
            h_key, data, len(data), None, None, 0,
            output, len(data), ctypes.byref(result), 0,
        )
        if status:
            raise OSError("BCryptDecrypt failed: %#x" % (status & 0xFFFFFFFF))
        if result.value != len(data):
            raise OSError("BCryptDecrypt returned unexpected length")
        return output.raw[:result.value]
    finally:
        if h_key:
            bcrypt.BCryptDestroyKey(h_key)
        if h_alg:
            bcrypt.BCryptCloseAlgorithmProvider(h_alg, 0)


def _decrypt_wechat_dat(blob, key, xor_key):
    """解密微信 4.x 的 V2 图片缓存文件，失败返回 None。"""
    try:
        if len(blob) < 31 or blob[:6] != b"\x07\x08V2\x08\x07":
            return None
        tail_size = struct.unpack_from("<I", blob, 10)[0]
        aes_size = len(blob) - 15 - tail_size
        if aes_size <= 0 or aes_size % 16:
            return None
        decrypted = _aes128_ecb_decrypt(blob[15:15 + aes_size], key)
        padding = decrypted[-1]
        if not 1 <= padding <= 16:
            return None
        if decrypted[-padding:] != bytes([padding]) * padding:
            return None
        head = decrypted[:-padding]
        tail = bytes(byte ^ xor_key for byte in blob[15 + aes_size:])
        return head + tail
    except (OSError, ValueError, struct.error):
        return None


class WeChatMediaResolver:
    """为图片/表情包消息找到可写入磁盘、可供浏览器显示的实际图片字节。"""

    def __init__(self, wechat_files_root=None, kvcomm_base=None):
        self._wechat_files_root = (
            Path(wechat_files_root) if wechat_files_root else None
        )
        self._kvcomm_base = Path(kvcomm_base) if kvcomm_base else None
        self._codes = None
        self._key_cache = {}
        self._emoji_cache = {}

    # ---- 微信目录、密钥 -------------------------------------------------

    def _data_roots(self):
        if self._wechat_files_root is not None:
            return [self._wechat_files_root]
        roots = []
        appdata = os.environ.get("APPDATA")
        if appdata:
            config_dir = Path(appdata) / "Tencent" / "xwechat" / "config"
            try:
                ini_files = list(config_dir.glob("*.ini"))
            except OSError:
                ini_files = []
            for ini_file in ini_files:
                try:
                    if ini_file.stat().st_size > 4096:
                        continue
                    value = ini_file.read_text(
                        encoding="utf-8-sig", errors="ignore"
                    ).strip()
                except OSError:
                    continue
                if not value or "\n" in value or "\r" in value or len(value) > 500:
                    continue
                path = Path(value)
                for candidate in (path, path / "xwechat_files"):
                    try:
                        if candidate.is_dir() and any(
                            item.is_dir() and item.name.startswith("wxid_")
                            for item in candidate.iterdir()
                        ):
                            roots.append(candidate)
                            break
                    except OSError:
                        continue
        home = Path.home()
        for candidate in (
            home / "Documents" / "xwechat_files",
            home / "Documents" / "WeChat Files",
            home / "xwechat_files",
        ):
            if candidate.is_dir():
                roots.append(candidate)
        unique = []
        seen = set()
        for root in roots:
            key = str(root).lower()
            if key not in seen:
                seen.add(key)
                unique.append(root)
        return unique

    def _find_account_dir(self, wxid):
        wxid = (wxid or "").strip()
        for root in self._data_roots():
            try:
                children = [item for item in root.iterdir() if item.is_dir()]
            except OSError:
                continue
            if wxid:
                for child in children:
                    if child.name == wxid or child.name.startswith(wxid + "_"):
                        return child
            else:
                candidates = [
                    child for child in children if child.name.startswith("wxid_")
                ]
                if len(candidates) == 1:
                    return candidates[0]
        return None

    def _get_codes(self):
        if self._codes is not None:
            return self._codes
        codes = []
        base = self._kvcomm_base
        if base is None and os.environ.get("APPDATA"):
            base = Path(os.environ["APPDATA"]) / "Tencent" / "xwechat"
        if base is not None:
            try:
                files = list(base.glob("net*/kvcomm/key_*"))
            except OSError:
                files = []
            def _mtime(path):
                try:
                    return path.stat().st_mtime
                except OSError:
                    return 0

            files.sort(key=_mtime, reverse=True)
            for item in files:
                match = _KVCOMM_CODE_RE.match(item.name)
                if not match:
                    continue
                code = match.group(1)
                if code not in codes:
                    codes.append(code)
        self._codes = codes
        return codes

    def _get_image_key(self, account_wxid, dat_blob):
        cached = self._key_cache.get(account_wxid)
        if cached is not None:
            return cached
        for code in self._get_codes():
            derived = hashlib.md5((code + account_wxid).encode()).hexdigest()
            key = derived[:16].encode("ascii")
            xor_key = int(code) & 0xFF
            probe = _decrypt_wechat_dat(dat_blob, key, xor_key)
            if probe is None:
                continue
            if _image_mime(probe) or probe.startswith(b"wxgf"):
                result = (key, xor_key)
                self._key_cache[account_wxid] = result
                return result
        return None

    # ---- 图片：本机缓存 .dat 查找与解密 --------------------------------

    def _candidate_dat_files(self, account, sender, md5, event_time):
        attach = account / "msg" / "attach"
        if not attach.is_dir() or not sender:
            return []
        month = ""
        timestamp = event_time
        try:
            if timestamp is not None:
                month = datetime.fromtimestamp(int(timestamp)).strftime("%Y-%m")
        except (TypeError, ValueError, OSError, OverflowError):
            month = ""
        chat_dir = attach / hashlib.md5(sender.encode("utf-8")).hexdigest()
        relative_names = (md5 + ".dat", md5 + "_t.dat", md5 + "_h.dat")
        candidates = []
        seen = set()

        def add(path):
            key = str(path).lower()
            if key not in seen and path.is_file():
                seen.add(key)
                candidates.append(path)

        if chat_dir.is_dir():
            if month:
                img_dir = chat_dir / month / "Img"
                for name in relative_names:
                    add(img_dir / name)
            try:
                month_dirs = sorted(
                    chat_dir.glob("*/Img"), key=lambda p: p.name, reverse=True
                )
            except OSError:
                month_dirs = []
            for img_dir in month_dirs:
                for name in relative_names:
                    add(img_dir / name)
        if not candidates:
            try:
                for path in attach.glob("*/%s/Img/%s*.dat" % ("*", md5)):
                    if path.name in relative_names:
                        add(path)
            except OSError:
                pass
        return candidates

    def _resolve_local_image(self, sender, wxid, event_time, md5):
        if not _MD5_RE.match(md5 or ""):
            return None
        account = self._find_account_dir(wxid)
        if account is None:
            return None
        account_wxid = wxid
        if not account.name == account_wxid and not account.name.startswith(
            (account_wxid or "") + "_"
        ):
            # 找不到事件里的 wxid 时，用账号目录名前缀再试一次。
            account_wxid = account.name.rsplit("_", 1)[0]
        candidates = self._candidate_dat_files(account, sender, md5, event_time)
        for path in candidates:
            try:
                if path.stat().st_size > _MAX_LOCAL_MEDIA_BYTES:
                    continue
                blob = path.read_bytes()
            except OSError:
                continue
            key_info = self._get_image_key(account_wxid, blob)
            if key_info is None:
                continue
            plain = _decrypt_wechat_dat(blob, *key_info)
            if plain is None:
                continue
            mime = _image_mime(plain)
            if not mime:
                # 查看版 .dat 可能是 wxgf(HEVC)，继续尝试缩略图/高清版。
                continue
            width, height = _image_dimensions(plain, mime)
            return {
                "media_data": plain,
                "media_mime": mime,
                "media_width": width,
                "media_height": height,
            }
        return None

    def resolve_local_image(self, sender, wxid, event_time, md5):
        """重试查找已落盘的微信图片缓存，不发起 CDN 请求。"""
        return self._resolve_local_image(sender, wxid, event_time, md5)

    # ---- 图片/表情包：远程下载 ------------------------------------------

    def _download_image(self, url):
        url = _safe_http_url(url)
        if not url:
            return None
        try:
            request = Request(
                url,
                headers={
                    "User-Agent": (
                        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                        "AppleWebKit/537.36 (KHTML, like Gecko) "
                        "Chrome/120.0 Safari/537.36"
                    ),
                    "Accept": "image/avif,image/webp,image/png,image/*,*/*;q=0.8",
                },
            )
            with urlopen(request, timeout=6) as response:
                data = response.read(_MAX_REMOTE_MEDIA_BYTES + 1)
        except Exception:
            return None
        if not data or len(data) > _MAX_REMOTE_MEDIA_BYTES:
            return None
        mime = _image_mime(data)
        if not mime:
            return None
        width, height = _image_dimensions(data, mime)
        return {
            "media_data": data,
            "media_mime": mime,
            "media_width": width,
            "media_height": height,
        }

    def _resolve_emoji(self, spec):
        url = _safe_http_url(spec.get("url") or "")
        if not url:
            return None
        cache_key = url
        if cache_key in self._emoji_cache:
            return self._emoji_cache[cache_key]
        asset = self._download_image(url)
        if asset is not None:
            self._emoji_cache[cache_key] = asset
        return asset

    def resolve(self, parsed, sender="", wxid="", event_time=None):
        """为解析结果补充 media_data 等字段；不会抛出异常到轮询主循环。"""
        spec = parsed.get("media_spec")
        if not spec:
            return parsed
        try:
            if spec.get("provider") == "wechat_image":
                asset = self._resolve_local_image(
                    sender or "", wxid or "", event_time, spec.get("md5") or ""
                )
                if asset is None and spec.get("url"):
                    asset = self._download_image(spec["url"])
            elif spec.get("provider") == "emoji_cdn":
                asset = self._resolve_emoji(spec)
            else:
                asset = None
        except Exception:
            asset = None
        if asset:
            parsed.update(asset)
        return parsed


_default_resolver = None


def prepare_incoming_message(ev, self_wxid="", resolver=None, resolve_media=True):
    """解析一条 wxhook incoming 事件（含图片/表情包的预处理）。"""
    msg_type = _to_int(ev.get("msgType"))
    content = ev.get("content")
    if not isinstance(content, str):
        content = "" if content is None else str(content)
    parsed = parse_message_content(msg_type, content)
    if resolve_media and parsed.get("media_spec"):
        global _default_resolver
        if resolver is None:
            if _default_resolver is None:
                _default_resolver = WeChatMediaResolver()
            resolver = _default_resolver
        resolver.resolve(
            parsed,
            sender=ev.get("from") or "",
            wxid=self_wxid or ev.get("to") or "",
            event_time=ev.get("time"),
        )
    parsed.pop("media_spec", None)
    parsed.setdefault("media_data", None)
    parsed.setdefault("media_mime", None)
    parsed.setdefault("media_width", None)
    parsed.setdefault("media_height", None)
    return parsed
