"""Windows のプロパティシステムが公開する URL とコメントを読み取る。"""

import ctypes as ct
import sys
from uuid import UUID


class Key(ct.Structure):
    _fields_ = [("fmtid", ct.c_ubyte * 16), ("pid", ct.c_uint32)]


def values(path):
    if sys.platform != "win32":
        return []
    # IPropertyStore::GetValue は読み取り専用。COM の初期化は呼出元のスレッドごとに対応する。
    props = ct.WinDLL("propsys")
    shell = ct.WinDLL("shell32")
    ole = ct.WinDLL("ole32")
    ptr, ref = ct.c_void_p, ct.byref
    initialized = ole.CoInitializeEx(None, 2) >= 0
    iid = (ct.c_ubyte * 16).from_buffer_copy(UUID("886d8eeb-8cf2-4446-8d02-cdba1dbdcf99").bytes_le)
    store = ptr()
    output = []
    try:
        # GPS_DEFAULT で読み取り専用のストアを取得する。
        if (
            shell.SHGetPropertyStoreFromParsingName(str(path), None, 0, ref(iid), ref(store)) < 0
            or not store
        ):
            return []
        table = ct.cast(store, ct.POINTER(ct.POINTER(ptr))).contents
        read = ct.WINFUNCTYPE(ct.c_long, ptr, ptr, ptr)(table[5])
        release = ct.WINFUNCTYPE(ct.c_ulong, ptr)(table[2])
        try:
            for name in (
                "System.Media.AuthorUrl",
                "System.Media.PromotionUrl",
                "System.Comment",
                "System.ItemUrl",
                "System.Link.TargetUrl",
                "System.Title",
                "System.Subject",
            ):
                key = Key()
                if props.PSGetPropertyKeyFromName(name, ref(key)) < 0:
                    continue
                variant = (ct.c_ulonglong * 3)()
                if read(store, ref(key), ref(variant)) < 0:
                    continue
                try:
                    text = ct.c_wchar_p()
                    if props.PropVariantToStringAlloc(ref(variant), ref(text)) >= 0 and text:
                        try:
                            if text.value:
                                output.append(text.value)
                        finally:
                            ole.CoTaskMemFree(text)
                finally:
                    ole.PropVariantClear(ref(variant))
        finally:
            release(store)
    finally:
        if initialized:
            ole.CoUninitialize()
    return output
