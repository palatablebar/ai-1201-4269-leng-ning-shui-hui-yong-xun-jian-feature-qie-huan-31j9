"""兼容每小时升与每分钟立方分米的遥测旧字段"""

from .service import apply_patch, evaluate

__all__ = ("apply_patch", "evaluate")
