# EPANET-OPL

**Version: v0.1.0**

**EPANET-OPL** (EPANET Optimizer - Light) is a Windows application for selecting discrete pipe diameters for a supported EPANET 2.2 model. It evaluates candidate designs with the EPANET hydraulic toolkit and uses single-objective optimization to search for a low-cost design that meets the entered hydraulic limits. The EPANET 2.2 hydraulic engine checks candidate designs against a minimum junction pressure and, optionally, a maximum pipe velocity.

The application supports multiple named pipe sets, fixed Existing pipes, forced New-pipe diameters, a compatibility check, and export of a separate optimized INP and run report. It does not overwrite the original input model.
The application can use multiple pipe sets, including sets for **existing pipes**.
The application result is the lowest-cost feasible design **found among those evaluated**, not a proof of global optimality. 
The optional **telescoping** setting attempts to keep upstream pipes at least as large as downstream pipes. This is not guaranteed for every flow path, especially in loops.

The current source also exposes S2ODE (differential evolution), S2OPS (particle swarm), and S2OML (surrogate-assisted search) in the method selector. These methods are outside the supported workflow described in this guide; use **S2OGA** for the deployment covered here.

## Documentation and sample

- [User guide (PDF)](src/epanet_opl/epanet_opl_help.pdf)
- [User guide source (Markdown)](docs/epanet_opl_help.md)
- [Example network](samples/GAsample1.inp)

The guide describes the installation, how to use with a worked example, limitations and troubleshooting. Select **?** in the application to open the installed PDF.

## Requirements and running

The Windows distribution is a standalone executable that does not require a separate Python installation or development tools. The ZIP contains the executable, PDF manual, sample network, one pipe-set catalog and the GPL license. This README and the Markdown guide remain outside the ZIP.

1. Obtain the EPANET-OPL distribution ZIP (**epanet_opl.zip**) (Windows 64-bit ZIP distribution).
2. Extract the ZIP to a folder on your computer.
3. The package contains **epanet_opl.exe**, **epanet_opl_help.pdf**, **GASample1.inp**, **HDPE-PE100.json**, and **LICENSE**.
4. Run `epanet_opl.exe`.
5. In the application, use **Browse...** to select a separately obtained
   **64-bit EPANET 2.2 toolkit DLL** (`epanet2.dll`), or set the
   `EPANET_OPL_DLL` environment variable before launch.
6. Open an EPANET `.inp` model compatible with the supported elements
   (see the user guide).

The EPANET 2.2 DLL is not supplied by this application. Obtain it separately
from a trustworthy official EPANET distribution and verify its redistribution
terms before use.

**For developers (running from source):**

If you are modifying or rebuilding the application from source, you will need
64-bit Python 3.11 or newer:

```powershell
py -3 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e .
python -m epanet_opl
```

Development and testing:

```powershell
python -m pip install -e ".[dev]"
python -m pytest
```

Build the standalone Windows executable:

```powershell
python -m pip install -e ".[deploy]"
python -m PyInstaller --noconfirm --onefile --windowed --name epanet_opl --paths src --collect-data epanet_opl --specpath build\pyinstaller --workpath build\pyinstaller-work src\epanet_opl\__main__.py
```

The executable is written to `dist\epanet_opl.exe`. The distribution ZIP is
assembled separately with the user-facing manual, sample network and selected
pipe-set catalog.

## Workflow

1. Load a compatible network and review its compatibility report and demand basis.
2. Create New and, if required, Existing pipe sets with model-compatible units.
3. Allocate sets and select Existing or forced diameters where appropriate.
4. Enter hydraulic limits and use **Evaluate inputs** to check entries.
5. Select S2OGA, configure its parameters and run
   it; review feasibility and the best design found.
6. Save a separate optimized INP and text report, and verify them independently.

The input evaluation is a consistency check, not a hydraulic simulation.
Project files restore saved allocations, selected diameters, limits and demand
mode. Pipe sets remain in the catalog inventory, and optimization settings must
be rechecked after loading. Older project files did not contain the full design.
The exported INP is a steady-state design copy with its demand multiplier
changed and demand-pattern references flattened. Restore appropriate demand
settings on a separate copy before carrying out time-varying checks.

## Important limitations

- One unpatterned fixed-head reservoir, no tanks, and a connected fixed layout;
  unsupported hydraulic features are reported by the compatibility checker.
- Peak-pattern mode is a single steady-state check, not a full EPS analysis.
- Different seeds and search parameters can produce different feasible designs.
- The result is the best feasible candidate found, not proof of the global
  optimum or of fitness for a real engineering project.
- Run history can contain the source network and design inputs; review it
  before sharing. Third-party license notices must be checked before release.

See the [user guide](docs/epanet_opl_help.md) for details.

## License and acknowledgements

EPANET-OPL is licensed under [GNU GPL version 3](LICENSE) (GPL-3.0-only).
Third-party components are subject to their own license terms and notices.
We acknowledge the EPANET, PySide6/Qt, NumPy, openpyxl and S2OGA contributors.
