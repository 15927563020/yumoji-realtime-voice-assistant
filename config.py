"""集中读取项目配置。"""
import json
import os

_HERE = os.path.dirname(os.path.abspath(__file__))

with open(os.path.join(_HERE, "config.json"), encoding="utf-8") as _f:
    CONFIG = json.load(_f)


def save_config(cfg: dict):
    """把运行期修改写回 config.json（保留注释外的全部字段）。"""
    with open(os.path.join(_HERE, "config.json"), "w", encoding="utf-8") as _f:
        json.dump(cfg, _f, ensure_ascii=False, indent=2)
    CONFIG.clear()
    CONFIG.update(cfg)
