# -*- coding: utf-8 -*-
"""MC 开服台入口（兼容原启动脚本）。实际实现位于 server/ 包。

运行：python server_client.py
"""
from server.app import main

if __name__ == "__main__":
    main()
