"""EPANET-OPL: a desktop application for sizing pipes in EPANET networks.

The ``core`` package contains domain models and validation; ``epanet`` reads
and writes input files and calls the native solver; ``optimization`` searches
the design space; and ``ui`` implements the PySide6 interface. Run the package
with ``python -m epanet_opl``; the entry point is in ``__main__.py``.
This package initializer does not load the GUI or the native DLL.
"""
