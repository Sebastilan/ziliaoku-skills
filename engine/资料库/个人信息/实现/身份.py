"""开源版身份桩:本地单用户,不认微信上游进程链。库取参数或环境 MB_VAULT,用户取 MB_USER(缺省 local)。"""
import os


class 拒绝(Exception):
    pass


def 探():
    return None


def 取():
    return (os.environ.get("MB_USER") or "local", (os.environ.get("MB_VAULT") or "").strip())


def 库(自报=""):
    return (os.environ.get("MB_VAULT") or 自报 or "").strip()


def 用户():
    return (os.environ.get("MB_USER") or "local").strip()
