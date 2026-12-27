# 双击打开可视化面板（.pyw 由 pythonw.exe 运行，不显示控制台窗口）
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from devices.ui.cli import run

if __name__ == "__main__":
    sys.exit(run(["panel"]))
