"""EPANET integration for reading, writing and evaluating input models.

The INP reader validates the supported network subset, the writer prepares
separate steady-state candidate files, and the DLL adapter calls EPANET 2.2.
Importing this package alone does not open a file or load the native DLL.
"""
