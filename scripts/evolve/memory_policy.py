"""诊断回执的 Memory 边界校验。

诊断进程必须显式报告 Memory 已禁用且未读取；缺失、类型错误或矛盾回执都
不能补写成成功状态，也不能进入评分。
"""

from typing import Any, Dict


class MemoryReceiptError(ValueError):
    """诊断或执行回执没有确认 Memory 边界。"""


def require_memory_receipt(result: Any, label: str = "诊断执行器") -> Dict[str, bool]:
    if not isinstance(result, dict):
        raise MemoryReceiptError(f"{label}回执必须是对象，无法确认 Memory 已禁用")
    for key in ("memory_disabled", "memory_used"):
        if key not in result:
            raise MemoryReceiptError(f"{label}缺少 {key} 字段，无法确认 Memory 边界")
        if type(result[key]) is not bool:
            raise MemoryReceiptError(f"{label}的 {key} 必须是布尔值，不能推断 Memory 边界")
    if result["memory_disabled"] is not True:
        raise MemoryReceiptError(f"{label}报告 Memory 未禁用，拒绝评分")
    if result["memory_used"] is not False:
        raise MemoryReceiptError(f"{label}报告读取了 Memory，拒绝评分")
    return {"memory_disabled": True, "memory_used": False}
