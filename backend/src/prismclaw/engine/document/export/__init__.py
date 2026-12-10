"""PrismDoc 导出：结构化节点 → 原生 OOXML；PDF 由调用方转换。"""

from .auto import export_prismdoc
from .ooxml import to_docx

__all__ = ["export_prismdoc", "to_docx"]
