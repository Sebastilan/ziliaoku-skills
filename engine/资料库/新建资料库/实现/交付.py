#!/usr/bin/env python3
"""交付(开源版):库建在本机,不发布网页、不签开通码、不发通知。保留原接口,建库任务照常调用。"""
import json, os, sys
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(__file__))
import 定位


def 发布(库id):
    """开源版不发布页面;返回库所在目录。"""
    return "(本机库,不发布网页)%s" % (定位.库根() / 库id)


def 开通(库id, wxid="", 备注=""):
    return {}


def 通知(wxid, 文字):
    return False


if __name__ == "__main__":
    print(json.dumps({"链接": 发布(sys.argv[1])}, ensure_ascii=False))
