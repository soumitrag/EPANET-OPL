"""Start the EPANET-OPL desktop application with ``python -m epanet_opl``.

``QApplication`` owns Qt's event loop, and ``MainWindow`` creates the workflow
tabs and connects their signals. The process exits with Qt's event-loop status.
Dependencies: Python's ``sys``, PySide6, and the project's UI package.
"""

import sys

from PySide6.QtWidgets import QApplication

from epanet_opl.ui.main_window import MainWindow


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("EPANET-OPL")
    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
