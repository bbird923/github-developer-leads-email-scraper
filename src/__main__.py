"""Python 模块入口：通过 `python -m src` 启动 Apify Actor。"""

import asyncio

from .main import main

if __name__ == "__main__":
    asyncio.run(main())
