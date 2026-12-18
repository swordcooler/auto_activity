# -*- coding: utf-8 -*-
import sys
import ctypes
import subprocess


def is_admin():
    try:
        return ctypes.windll.shell32.IsUserAnAdmin()
    except Exception:
        return False


def run_as_admin():
    if not is_admin():
        try:
            args = sys.argv[1:] if getattr(sys, "frozen", False) else sys.argv
            params = subprocess.list2cmdline(args)
            result = ctypes.windll.shell32.ShellExecuteW(
                None, "runas", sys.executable, params, None, 1
            )
            if result <= 32:
                raise OSError(f"ShellExecuteW 返回 {result}")
            return True
        except Exception as e:
            print(f"提权失败: {e}")
    return False


if __name__ == "__main__":
    if run_as_admin():
        sys.exit(0)

    import tkinter as tk
    from gui import App
    root = tk.Tk()
    app = App(root)
    root.mainloop()
