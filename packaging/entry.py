# -*- coding: utf-8 -*-
"""PyInstaller 入口。"""
import sys

from mailctl.app import main

if __name__ == "__main__":
    sys.exit(main())
