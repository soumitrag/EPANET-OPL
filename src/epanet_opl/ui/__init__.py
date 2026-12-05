"""PySide6 windows, tabs and background workers for the desktop application.

``MainWindow`` coordinates the network, catalog, design and optimization
widgets. Long-running optimization uses workers and Qt signals; engineering
models and solver logic live outside this package.
"""
