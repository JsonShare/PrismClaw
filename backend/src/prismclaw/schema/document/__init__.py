"""PrismDoc 文档契约（wire / 持久化共用，camelCase）。

符号全部定义在 :mod:`prismclaw.schema.document.types`，该模块的
``__all__`` 是本包唯一的导出清单；这里只做一次转发，不重复维护第二份。
"""

from prismclaw.schema.document.types import *  # noqa: F401,F403
from prismclaw.schema.document.types import __all__  # noqa: F401
