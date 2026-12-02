"""开发启动入口：python run.py"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from tape_library.app import main

if __name__ == "__main__":
    main()
