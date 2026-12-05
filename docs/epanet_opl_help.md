---
title: "EPANET-OPL"
subtitle: "User Guide and Technical Reference"
lang: en
---

<style>
body { font-family: Arial, sans-serif; color: #172334; line-height: 1.4; }
h1, h2, h3 { color: #174b78; break-after: avoid; }
h1 { border-bottom: 1px solid #aac2d5; padding-bottom: 0.15em; }
figure { margin: 0.6em auto; text-align: center; break-inside: avoid; }
figure img { max-width: 100%; max-height: 110mm; width: auto; height: auto; object-fit: contain; }
li > figure, li > table { position: relative; left: -0.85em; }
figcaption, caption { text-align: center; font-size: 9pt; color: #435367; }
caption { caption-side: top; padding-bottom: 0.3em; }
table { display: table; overflow: visible; border-collapse: collapse; width: auto; max-width: 100%; margin: 0.6em auto; font-size: 9pt; }
th, td { border: 1px solid #aebac5; padding: 5px; vertical-align: top; }
th { background: #e8f0f7; }
tr { break-inside: avoid; }
pre { white-space: pre-wrap; overflow-wrap: anywhere; }
@media print {
  @page {
    size: A4;
    margin: 17mm;
    @bottom-center { content: counter(page); font: 9pt Arial, sans-serif; color: #435367; }
  }
  body { font-size: 10pt; max-width: none; padding: 0; }
  a { color: #174b78; }
}
</style>

# 1. Purpose, scope and limitations

**EPANET** is a hydraulic simulation tool: it evaluates the hydraulic behavior of a specified network, but it does not by itself select pipe sizes or produce an optimized design. **EPANET-OPL** addresses this design requirement by repeatedly generating candidate pipe-diameter combinations, using EPANET to simulate each candidate, and retaining the lowest-cost feasible solution found.

**EPANET-OPL** (EPANET Optimizer - Light) is a Windows application for selecting discrete pipe diameters for a supported EPANET 2.2 model. It evaluates candidate designs with the EPANET hydraulic toolkit and uses single-objective optimization to search for a low-cost design that meets the entered hydraulic limits. The EPANET 2.2 hydraulic engine checks candidate designs against a minimum junction pressure and, optionally, a maximum pipe velocity.

## 1.1 Scope
The deployment covered by this manual uses **S2OGA**, a simple single-objective genetic algorithm. Its objective is to minimize modeled new-pipe cost, subject to minimum pressure at every junction and, optionally, a maximum velocity in every pipe. Existing pipes are fixed and uncosted. New pipes with a forced diameter remain costed but are not search variables.

The application can use multiple pipe sets, including sets for **existing pipes**.

The application result is the lowest-cost feasible design **found among those evaluated**, not a proof of global optimality. Genetic algorithms are stochastic heuristics. Results can vary by seed, input, settings, solver, and software build.

The optional **telescoping** setting attempts to keep upstream pipes at least as large as downstream pipes. This is not guaranteed for every flow path, especially in loops; see section 9.4.

The current source also exposes S2ODE (differential evolution), S2OPS (particle swarm), and S2OML (surrogate-assisted search) in the method selector. These methods are outside the supported workflow described in this guide; use **S2OGA** for the deployment covered here.


## 1.2 Limitations

The present version of the application supports an EPANET 2.2 network with a **single fixed-head source**. It operates in **steady-state** or **peak-pattern** demand mode and does not support networks containing a **Tank**. It does not perform a full **Extended Period Simulation (EPS)**.
The peak-pattern mode calculates a single steady-state peak-demand check and must not be used as a substitute for EPS analysis.

The application reads an EPANET 2.2 input (.inp) file, a user-supplied catalog of pipe choices and costs, and design limits. After an optimization run, it writes a separate optimized input file ready to be used for modelling and an additional text report. It does not replace engineering judgment, verify construction costs, or prove that the cheapest possible design has been found. Review the model, assumptions and outputs independently before using the optimized input file.

## 1.3 Special attention
Special attention is required during the optimization process:

1. Use a network with a **single fixed-head source** and no **tanks**.
2. Select the appropriate demand multiplier.
3. Select the appropriate pipe sets during allocation.
4. Review the minimum diameter in each pipe set.
5. Check **currency**, **pipe diameter**, **roughness** and **cost** units for consistency with the model.

# 2. Requirements and installation

## 2.1 Requirements

* 64-bit Windows.
* **64-bit EPANET 2.2 DLL**, usually named **epanet2.dll**. The EPANET 2.2 DLL is not bundled. Obtain it from a trusted official EPANET distribution and verify its redistribution terms. If a compatible 64-bit **epanet2.dll** is already available on the computer, use that file instead of downloading a separate copy.
* An EPANET input (.inp) file compatible with the restrictions in section 13.1.
* Pipe catalogs with suitable diameter, roughness, and cost entries.

The packaged application is intended to run without a separate Python installation. Extract the distribution ZIP to a user-writable folder and run **epanet_opl.exe**. Keep the executable and packaged resources together.

## 2.2 Installation and running the application

Extract the EPANET-OPL distribution ZIP (**epanet_opl.zip**) to a local, user-writable folder.
The package contains the executable **epanet_opl.exe**, the user manual and help **epanet_opl_help.pdf** (this file) and a sample input file.

Keep the executable **epanet_opl.exe** and its packaged resources together. The distribution is intended to include this manual and sample input and pipe-catalog files.

Run **epanet_opl.exe** by double-clicking it.

## 2.3 EPANET 2.2 DLL

At runtime, a 64-bit EPANET 2.2 DLL (**epanet2.dll**) is required. Obtain it separately or browse to a compatible DLL already available on the computer. Loading a model does not itself run hydraulics; the DLL is used when optimization evaluates designs. The selected path is remembered, but the file must remain accessible at that location. Alternatively, set `EPANET_OPL_DLL` before launch when no DLL path has been saved.

## 2.4 Project files and locations

Project and output files are saved wherever the user chooses. A project references the source network and named pipe sets; keep those files and sets available when reopening it. Optimization settings must be rechecked after loading a project.

## 2.5 Opening Help

Select **?** at the top right of the application window to open the help file **epanet_opl_help.pdf**. If the PDF is missing or the operating system cannot open it, a warning appears. 

# 3. Form layout and controls

Figure 1 shows the application window before a network is loaded.

![Figure 1: Blank Network Window.](help-images/Figure1.png)

## 3.1 Form layout
The main window contains a title bar, a toolbar, six tabs and a status bar.

The title bar displays the application name and the standard window controls. There is no separate Exit button in the application.

Below the title bar are **Open EPANET model...**, **Save Project**, **Load Project**, the **EPANET DLL:** path field, **Browse...** and **?**.

The six tabs represent the normal workflow. 

The bottom status bar displays messages during operation. Initially, it displays **Open an EPANET model to begin**.

## 3.2 Form controls
- **Open EPANET model...** opens an EPANET 2.2 input (.inp) file and displays the network summary and compatibility report.
- **Save Project** writes an **.eopl** JSON file referencing the network and recording pipe-set allocations, selected existing and forced diameters, hydraulic limits and demand mode. Save each allocated pipe set in the catalog first.
- **Load Project** restores those settings or asks the user to locate the network if necessary. Named pipe sets must still be available in the catalog inventory.
- **Browse...** selects the EPANET 2.2 DLL and displays its path in the adjacent field.
- **?** opens the PDF help manual.

**Important** - A worked example is provided in Section 11, detailing how to use each tab and its features using several screenshots.

# 4. Network tab

The **Network** tab displays the network summary and compatibility report after an EPANET input file is opened. Selecting the DLL is required for optimization, not for loading the model.

The selected model path appears at the top. **Network Summary** shows the model's reservoir count and identity, head, junction and pipe counts, independent loop count, effective base demand, and tank count. **Hydraulic options** show flow units, headloss formula, default pattern and its maximum factor, demand multiplier, and demand model.

Verify the network summary and hydraulic options before proceeding.

The **Compatibility report** at the bottom lists errors and warnings. Errors prevent use until corrected. Warnings identify retained content not evaluated by the optimizer and require review.

Under **Design demand**, select the demand basis:

- **Steady-state** uses the model's global demand multiplier.
- **Extended-period** multiplies the global demand multiplier by the governing peak factor, then performs one steady-state peak-demand check. Despite the control label, this is not an EPS time-series simulation.

The governing factor is normally the maximum across defined patterns. Nonzero demands without a pattern contribute a factor of 1.0, which governs if every defined pattern's maximum is below 1.0. If there are no patterns, the factor is 1.0. Review the displayed final multiplier. If an unused pattern sets the maximum, confirm that it should govern before proceeding. Reopen and edit the source input file if the basis is wrong.

The selected multiplier is applied once; demand patterns given in the model, if any, are neutralized during candidate solves.

# 5. Pipe catalog tab

On the **Pipe catalog** tab, create or import the pipe sets used in optimization. Figure 2 shows the tab with sample data.

![Figure 2: Pipe catalog showing the sample pipe set.](help-images/Figure2.png)

This tab is divided into two sections.

The upper section, named **Available pipe set**, displays saved sets. The lower section, named **Add new pipe set**, acts as an editor for creating New or Existing pipe sets.

SI models use diameter in mm and cost per metre; US customary models use inches and cost per foot. Catalog roughness must match the model headloss formula: Hazen-Williams C, Darcy-Weisbach roughness (Manning's formula is not available with this deployment). Darcy-Weisbach roughness is entered in mm and converted internally for US models. Multiple New sets used together must have matching diameter units, roughness formula, and currency. Legacy imported sets may lack unit metadata and should be checked or recreated.

**Important** - A worked example is provided in Section 11, detailing how to use each tab and its features using several screenshots.
 
## 5.1 Available pipe set

The **Available pipe set** list shows the saved pipe sets, if any. This section contains **Import file...**, **Import CSV...**, **Import workbook...**, **Delete set** and **Save as...** buttons.

- **Import file...** imports a saved pipe set from a JSON file.
- **Import CSV...** imports a pipe set from a CSV file.
- **Import workbook...** imports one or more pipe sets from a workbook. A template is available for creating several pipe sets at once.
- **Delete set** deletes a pipe set.
- **Save as...** saves a pipe set under a different name.

All pipe sets appear in the **Available pipe set** drop-down list. A valid imported pipe set is displayed automatically. A New or Existing pipe set created in the lower section is also displayed automatically.

Duplicate pipe sets are skipped; a name conflict with different data offers Skip, Replace or Rename. Review imported units and costs before use. Workbook sheets specify **Roughness formula** (H-W or D-W) and **Cost unit** (m or ft) as metadata above the column headers. If omitted,
the same legacy defaults apply. D-W roughness values must be in mm. Exported JSON records retain the original per-foot price alongside the normalized per-metre price used internally for calculations.

Once prepared, pipe sets remain available until deleted.

Saved sets remain visible in the **Pipe set allocation** section (next tab).

**Important:**
See section 6.3 for assigning pipe categories to pipe ranges.

## 5.2 Add new pipe set

The lower section adds New or Existing pipe sets for use in the network. An Existing pipe set represents pipes already present in the model and designated for reuse. The user can add more than one Existing pipe set to a model.

This section contains **New set**, **Existing set**, **Save**, **Add row**, **Remove selected rows**, **Export file...** and **Excel template...** buttons.

- **New set** starts a new design set or switches the current draft to New.
- **Existing set** switches the current draft to an existing pipe set. Rows are retained and costs are set to zero; switching back to New restores their previous costs.
- **Save** opens the **Save pipe set** dialog. Choose **Cancel** to keep editing without saving, **Save** to save and continue editing, or **Save and Clear** to save and clear the editor for another set. The saved set appears in **Available pipe set**.
- **Add row** adds a row to the editor; **Remove selected rows** removes the selected rows.
- **Export file...** exports a pipe set.
- **Excel template...** generates a template for preparing and importing multiple New or Existing sets.

**Important** - See the worked example in section 11.

### 5.2.1 Entering a New pipe set
 
Enter the name of the pipe set and its currency code in the appropriate text boxes. A new session defaults to a New set. Select **Existing set** for pipes that are already present in the model network.

Fill in the pipe table with pipe material, pipe diameter (inner diameter), roughness and fully inclusive cost.
By default, the loaded model's diameter unit (mm or inches) and headloss formula (H-W or D-W) are used for roughness. H-W uses C (unitless); D-W roughness is entered in mm regardless of the unit system. EPANET's US D-W input is converted to thousandths of a foot when evaluating or exporting a design.

During data entry, an additional row appears when the last row is edited, and Tab moves through the editable cells. New rows inherit the first row's material, which can be changed individually. Blank automatic rows are not saved.

Select **Save** when the entries are ready (see section 5.2).

Saved sets retain their own formula and units when another network is opened.
Prices must be nonnegative and diameter and roughness must be positive. A set cannot contain duplicate material-and-diameter pairs. Multiple New sets used in one design must use the same currency and the model's diameter unit. No currency conversion or additional installation factor is applied.

### 5.2.2 Entering an Existing pipe set

Existing pipes in the network may be defined separately. An **Existing** set lists available fixed-pipe materials, diameters and roughness values; its cost is fixed at zero. Diameters must be unique within an Existing set. Existing pipes are not GA variables.
When a pipe set is created for existing pipes, the set is automatically marked as **Existing: ...**. All other pipe sets are marked as **Design: ...**.

Select **Save** when the entries are ready (see section 5.2).

Assign existing pipe IDs and select their diameters in the **Pipe set allocation** tab.

**Important** - A worked example is provided in Section 11, detailing how to use each tab and its features using several screenshots.

# 6. Pipe set allocation

Select the pipe sets available on the **Pipe catalog** tab, including any existing pipe sets, for the model. Different pipe IDs may use different sets; see section 6.3 for the restriction on multiple categories for the same pipe.


![Figure 3: Pipe set allocation tab.](help-images/Figure3.png)

This tab is divided into two sections.

The upper section, named **Pipe set allocation**, is where the user selects the desired pipe sets for groups of pipes. The lower section, named **Existing Pipes**, lists the existing pipe IDs selected in the allocation section.

## 6.1 Pipe set allocation

In the **Pipe set allocation** section, select the pipe sets applicable to the model network. Only pipe sets shown in the Catalog section are available here. Any number of pipe sets may be selected, including existing-pipe sets.

The section contains columns named **Pipe IDs**, **Pipe set**, **Default**, **Existing** and **No. of pipes**, as well as **Add pipe-set allocation** and **Remove selected allocation** buttons.

Initially, one default row assigns all network pipes to a pipe set. Select the desired default set from its **Pipe set** drop-down list.

To enter another group of pipes, select **Add pipe-set allocation**. A new row is added.
For the second group, enter the desired pipe IDs in the **Pipe IDs** text box. IDs and ranges may be entered, for example, as **P1**, **P3**, **P9-P11**. 
When a second allocation row specifies pipe IDs, those pipes are removed from the first (default) allocation row.

Select the desired **Pipe set**. Select **Default** only if this row should become the default allocation. The **Existing** check box is selected automatically when an Existing set is chosen. Verify the count in **No. of pipes**.

**Remove selected allocation** removes the selected row. 

Check the existing classification matches the set. Resolve invalid, unknown or overlapping assignments shown in the status.

A detailed allocation example is given in section 11.

## 6.2 Existing Pipes 

If an Existing pipe set is assigned in the **Pipe set allocation** section, every pipe assigned to that set appears in the **Existing Pipes** section. Select the diameter of each existing pipe; the set supplies the roughness.
The diameter in the original network, if any, is not used for such a pipe. 
Existing pipes are not GA variables. Closed pipes are not GA variables.

## 6.3 Multiple Pipe Categories 

Pipe sets can be defined in separate categories. For example:

- HDPE: pipe diameters ranging from 63 mm to 440 mm, with their associated costs per metre.
- UPVC: pipe diameters ranging from 62 mm to 430 mm, with different costs per metre.

In the current version of the program, each pipe can be optimized using only one selected category. For a pipe set of 300 pipes (P1-P300), the user can assign different categories to different groups of pipes—for example, HDPE for P1–P124 and UPVC for P125–P300. However, the user cannot select both HDPE and UPVC categories for all of the 300 pipes at the same time.

If the user wants to consider optimization using both HDPE and UPVC options for every pipe, the user should create a third category pipe set that combines the options from both categories. For example, the user can name it HDUP, then add all the HDPE and UPVC pipe diameters and their corresponding costs per metre to that single pipe set in **Catalog** tab and select HDUP for all pipes in the network (P1–P300). The program will then optimize all the pipes using the combined set of diameter and cost options.

Open new pipes without a forced diameter are the GA variables. Existing pipes retain the selections made on the allocation tab and contribute no pipe cost.
**S2OGA** searches for the lowest-cost feasible network based on the selected pipe sets. Be careful when choosing the minimum diameter in a pipe set, because it can strongly influence the least-cost design.


# 7. Review Pipes

The **Review Pipes** tab shows all network pipes and their allocations. New pipes are marked **N**, and existing pipes are marked **E**. A New pipe can be assigned a fixed diameter from its allocated set; it remains costed but is not a GA variable. Figure 4 shows the tab.

![Figure 4: Pipe review tab with allocated sets and diameter options.](help-images/Figure4.png)

All pipes in the model network are displayed in the **Review pipes** section. The table contains the columns **Pipe Id**, **Start**, **End**, **Length**, **New/Existing**, **Dia.**, **Pipe Set**, **Dia. Option**, **Set Dia.** and **Status**.


- **Pipe Id** shows the pipe ID.
- **Start** and **End** show the pipe's start and end nodes.
- **Length** shows the length in the model unit.
- **New/Existing** marks New pipes as **N** and existing pipes as **E**.
- **Dia.** shows the diameter of each existing pipe.
- **Pipe Set** shows the allocated pipe set.
- **Dia. Option** selects a fixed diameter for a New pipe.
- **Set Dia.** selects the desired diameter from the available drop-down list. The pipe remains costed but is not optimized.
- **Status** shows the pipe's status in the model.

The review table sizes its columns for readability; use horizontal scrolling if the window is too narrow to show all columns at once.

# 8. Design and evaluation

On the **Design and evaluation** tab, enter the required **minimum pressure at every junction** and, optionally, the **maximum pipe velocity**, using the displayed model units. Select **Evaluate inputs** to check entries and assignments against the model. See Figure 5.

![Figure 5: Design and evaluation tab.](help-images/Figure5.png)

This is an input consistency check: it does **not** solve hydraulics, run the GA or calculate cost. Fix any reported mismatches before optimization.

**Important** - A worked example is provided in Section 11, detailing how to use each tab and its features using several screenshots.

# 9. Optimize

On the **Optimize** tab, select the GA parameters, run optimization, review progress and save results. Figure 6 shows the tab.


![Figure 6: Optimization tab.](help-images/Figure6.png)

The **Optimize** tab is arranged in four groups:

1. Optimization-method parameters.
2. The buttons **Run optimization**, **Pause**, **Stop**, **Save results...** and **Save current result...**.
3. The status of the optimization run.
4. The optimization results.

The optimization methodology is **S2OGA** (Simple Single Objective Genetic Algorithm) by default.

## 9.1 Optimization parameters selection

In **Optimization settings**, select the desired GA parameters.

  | Setting | Meaning |
  |---|---|
  | Population size | Number of designs in each generation; at least 2. |
  | Maximum generations | Search limit, at least 1. |
  | Tournament size | Number of candidates sampled for selection. |
  | Crossover probability | Probability of crossover; S2OGA uses uniform or two-point crossover. |
  | Mutation probability per individual | Probability of mutating an offspring. |
  | Mutation probability per gene | Chance per pipe when mutation occurs; S2OGA auto uses 1.5 divided by the number of optimized pipes, capped at 1. |
  | Elite designs kept | Best designs retained; must be below population size. |
  | Stop after generations without improvement | Stall limit; 0 switches it off. |
  | Random seed | Makes repeat runs reproducible within the same engine and environment. |
  | Include the all-largest-diameter design | Adds the largest catalog choice for each optimized pipe, subject to telescoping repair. |
  | Implement telescopic design | Applies the optional telescoping repair described in section 9.4. |

  : Table 1: S2OGA optimization settings

## 9.2 Optimization run

Several optimizations can be run in sequence and their results compared.

- **Run optimization** starts the run. Progress, elapsed time, average timings and results are displayed in the status and results areas.
- **Pause** pauses the run after the current generation. Select **Start** to resume.
- **Stop** requests termination after the current generation.
- **Save results...** exports the lowest-cost feasible design from all comparable runs, including the current run.
- **Save current result...** exports the best feasible design from the current run, even if an earlier run was cheaper.

Both save buttons write an optimized **.inp** file and a text report with the same name and a .txt extension in the chosen folder. If the report already exists, the user is asked before it is replaced. When a completed current run has no feasible design, **Save current result...** offers a report only.

The exported INP is a steady-state design copy: its demand multiplier is changed and its demand-pattern references are flattened. Restore appropriate demand settings on a separate copy before carrying out time-varying checks. The source INP is not overwritten.


## 9.3 Optimization status

During an active run, the current result is available after a generation finds a feasible design; its report describes the run as still in progress. The average per design evaluation is elapsed time divided by the number of evaluations, including optimization overhead; it is not an EPANET-only timing. S2OGA uses a bounded cache, so an evicted design may be evaluated again. Reported evaluation counts include those repeat evaluations. The history records per-generation costs, not a separate hydraulic snapshot for every generation; the current and final best designs remain available.

## 9.4 Optimization results
During successive runs, the previous least cost and current cost are displayed for comparison.

The GA engine, S2OGA, implements feasibility-first selection: feasible candidates rank ahead of infeasible ones, and failed hydraulic solutions are unusable.
S2OGA starts with a mixture of catalog-based graded and random designs; it does not require the input diameters to describe an existing design. When enabled, telescoping repair uses baseline flow direction and source-rooted network levels. This limits the search space and can change the result. Equal-level and feedback edges, later flow reversals, fixed pipes and unreachable pipes are not guaranteed to telescope; inspect warnings. A bounded cost-reduction pass follows the generations unless the run is stopped; its improvements appear in the final result, not the generation history.

The previous comparable best and current cost are shown separately. History compares matching model content, design data, demand basis and limits.

# 10. Cost and hydraulic checks

The total pipe cost is the sum of pipe length multiplied by the selected catalog's unit cost for New pipes, including New pipes with a forced diameter. Existing fixed pipes are not costed. The catalog price should include all components of the intended unit cost; no additional factor is added.

All junctions are checked against the minimum pressure. When supplied, the maximum velocity is checked for applicable pipes. A candidate is feasible only when the hydraulic solution is usable and the selected limits are met.
The report records inputs, design and hydraulic information for review.

# 11. Worked example: GAsample1

This example shows how an existing network can be prepared for optimization when some pipes are already in place and the remaining pipes are new. Follow the tabs in order and compare the entries on screen with the descriptions below. The supplied results are an example of one run, not a design recommendation or a guarantee that the same result will be found with different settings.

The example file **GAsample1.inp** is available in the **samples** folder.

The network has one fixed-head reservoir, R1, with a total head of 20 m; 30 junctions; and 35 pipes. The base demand is 116.00 LPS, the flow units are LPS, and the headloss formula is Hazen-Williams. The network map is a schematic of the model connections, not a survey drawing.

![Figure 7: GAsample1 network map, showing reservoir R1 and the connected junctions and pipes.](help-images/Figure7.png)

## 11.1 Load the network and prepare the pipe sets

1. Select the compatible 64-bit EPANET 2.2 DLL in the main window. Next, open `samples/GAsample1.inp`. On the **Network** tab, check that the displayed source, junction, pipe and demand information matches the model. Read the compatibility report and address any warnings that affect the intended analysis before continuing.

   ![Figure 8: Network tab after loading GAsample1.inp and selecting the EPANET 2.2 DLL.](help-images/Figure8.png)

2. Open **Pipe catalog**. The upper area lists pipe sets already available to the application; the lower area is where a new set is entered. In this example, create one New set and one Existing set.

   ![Figure 9: Pipe catalog with an available pipe set displayed in the upper list.](help-images/Figure9.png)

3. In the lower area, enter `PVC140` as the name of the new design pipe set, enter `INR` as its currency, and enter the following New-pipe choices. The New/Existing column is marked **New** by default. Costs are in INR per metre and roughness values are Hazen-Williams C values. Use Tab to move between cells; a new row is generated automatically.

   | Material | Diameter (mm) | H-W C | Cost (INR/m) |
   |---|---:|---:|---:|
   | PVC | 100 | 140 | 350 |
   | PVC | 125 | 140 | 390 |
   | PVC | 150 | 140 | 460 |
   | PVC | 200 | 140 | 570 |
   | PVC | 250 | 140 | 690 |
   | PVC | 300 | 140 | 820 |

   : Table 2: PVC140 New-pipe choices

   Check the entered rows before saving. Figure 10 shows the new set in the lower editor.

   ![Figure 10: Pipe catalog with the PVC140 New-pipe set entered in the lower editor.](help-images/Figure10.png)

4. Once the entries are correct, select **Save** to open the **Save pipe set** dialog. Choose **Save and Clear** to save the set and clear the editor. The saved set appears in **Available pipe set**.

5. Add a second set for pipes already in the network. Enter `DI130` as the set name and select **Existing set**. The New/Existing column is now marked **Existing**. Existing pipes have no new-pipe cost; the application fixes their cost at zero. Their roughness comes from this set. Enter the following data.

   | Material | Diameter (mm) | H-W C | Cost |
   |---|---:|---:|---:|
   | DI | 200 | 130 | 0 |
   | DI | 250 | 130 | 0 |
   | DI | 300 | 130 | 0 |
   | DI | 350 | 130 | 0 |

   : Table 3: DI130 Existing-pipe choices

   The screenshot shows `PVC140` saved in the upper list while `DI130` is being entered as an Existing set below it.

   ![Figure 11: PVC140 is available above while the DI130 Existing-pipe set is being prepared below.](help-images/Figure11.png)

6. Once the entries are correct, select **Save**, then **Save and Clear**. The saved set appears in **Available pipe set**.


   ![Figure 12: Save pipe set confirmation with Save and Clear selected.](help-images/Figure12.png)

7. Verify that `DI130` now appears in the upper **Available pipe set** list. Both `PVC140` and `DI130` are available for allocation, along with any other saved sets.

   ![Figure 13: The saved DI130 Existing-pipe set is visible in the Available pipe set list.](help-images/Figure13.png)

## 11.2 Allocate new and existing pipes

8. Open **Pipe set allocation**. The first row assigns a pipe set to a group of pipe IDs. In Figure 14, one design set is currently the default for all pipes. Change that design-set choice to `PVC140` for this example. The set chosen here is only a starting allocation; the existing pipes will be listed separately in the next row.

   ![Figure 14: Pipe set allocation before changing the current design set to PVC140.](help-images/Figure14.png)

9. Select `PVC140` for the default allocation. The row should cover all 35 pipes for now; `PVC140` will apply to the pipes that are not later assigned to another row.

   ![Figure 15: PVC140 selected as the default design pipe set.](help-images/Figure15.png)

10. Select **Add pipe-set allocation** to add another row. Enter `P1, P2, P11, P28` as the pipe IDs and choose `DI130`. Because `DI130` is an Existing set, the **Existing** check box is selected automatically and the pipe count is updated to four. When the existing pipe IDs are entered in **Pipe set allocation**, the lower **Existing Pipes** section is populated with those same IDs automatically. Verify the IDs and count before moving on.

   ![Figure 16: DI130 assigned to P1, P2, P11 and P28; the Existing option and four-pipe count are shown, and the Existing Pipes section is populated.](help-images/Figure16.png)

11. In **Existing Pipes**, choose the diameter already present for each pipe. For this example, P1 is 350 mm, and P2, P11 and P28 are each 200 mm. The roughness is supplied by `DI130` (H-W C = 130); the diameter recorded in the original network file is not used for these assigned existing pipes. Verify each selection.

   ![Figure 17: Existing pipe diameters entered for P1, P2, P11 and P28.](help-images/Figure17.png)

## 11.3 Review, evaluate and run the optimization

12. Open **Review Pipes**. The tab lists all 35 pipes with their allocation and status. Check that the four existing pipes have the selected fixed diameters and the other 31 pipes are New. A New pipe can be fixed at a selected diameter by choosing its **Dia. Option**; a fixed New pipe is still costed but is not optimized. No New pipes are forced to a fixed diameter in this example, so leave those options unselected.

   ![Figure 18: Review Pipes lists the network pipes; the New pipes have no forced diameter selected.](help-images/Figure18.png)

13. On **Design and evaluation**, enter `10` in **Minimum pressure at every junction (m)**. Leave **Maximum pipe velocity** blank for this example. Select **Evaluate inputs** and review the result. The example reports no mismatches, with 31 New pipes, four Existing pipes and 31 pipes to be optimized. When the entries are consistent, continue to **Optimize**.

   ![Figure 19: Design and evaluation tab with a 10 m minimum pressure and a successful input check.](help-images/Figure19.png)

14. On **Optimize**, select **S2OGA** and review the search settings before the run. Figure 20 shows the Telescoping option selected, as it is by default, and the all-largest-diameter design included in the initial population. Choose settings appropriate to the model and available run time; the values shown in the screenshots are example settings, not requirements.

   ![Figure 20: Optimization tab before a run, with Telescoping selected.](help-images/Figure20.png)

15. To run the comparison without Telescoping, clear **Implement telescopic design** and select **Run optimization**. Figure 21 shows an example completed run with Telescoping cleared. The displayed search settings include a population of 120, a maximum of 5,000 generations, tournament size 2, crossover probability 0.850, individual mutation probability 0.500, automatic per-gene mutation, two elite designs, and a stall limit of 800. The run shown stopped after finding a best feasible design at generation 874. Your run may take a different number of generations and may find a different result.

   ![Figure 21: Completed optimization run with Telescoping cleared and a best feasible cost of INR 2,837,700.](help-images/Figure21.png)

16. Review the result and save it as a separate optimized network file. The supplied non-telescopic result has a new-pipe cost of **INR 2,837,700**. The recorded result with Telescoping enabled is **INR 2,852,800**. These are the costs reported for the two example runs; results can vary with the search settings, seed, software and hydraulic engine.

   ![Figure 22: GAsample1 network after optimization, showing the existing pipes and the resulting pipe diameters and junction pressures.](help-images/Figure22.png)

In the saved non-telescopic network, the four existing pipes are P1 (350 mm), P2 (200 mm), P11 (200 mm) and P28 (200 mm). They use DI with H-W C = 130. The other 31 pipes are New PVC pipes with H-W C = 140. The detailed tables below describe the supplied non-telescopic result. Existing pipes are fixed and are not included in the new-pipe cost.

## 11.4 Network summary and pipe sets

| Network item | Supplied example data |
|---|---|
| Source | 1 reservoir, R1; fixed total head 20 m |
| Junctions | 30 |
| Pipes | 35 |
| Total pipe length | 8,070 m |
| Tanks / pumps / valves | 0 / 0 / 0 |
| Total base demand | 116 LPS |
| Demand multiplier | 1 |
| Default pattern | OPL_FLAT (multiplier 1.0) |
| Flow units | LPS |
| Headloss formula | Hazen-Williams |
| Simulation | Steady-state (duration 0:00) |
| Pipe roughness | H-W C = 130 for 4 Existing pipes; H-W C = 140 for 31 New pipes |

: Table 4: Example network summary

The two pipe sets used in this example are:

| Set | Type | Material | Available diameters (mm) | H-W C | Cost |
|---|---|---|---|---:|---|
| PVC140 | New | PVC | 100, 125, 150, 200, 250, 300 | 140 | INR 350, 390, 460, 570, 690 and 820 per metre, respectively |
| DI130 | Existing | DI | 200, 250, 300, 350 | 130 | INR 0; existing pipes are not costed |

: Table 5: Example pipe sets

## 11.5 Junction demands

| Node | Demand (LPS) | Node | Demand (LPS) | Node | Demand (LPS) |
|---|---:|---|---:|---|---:|
| J1 | 8.1429 | J11 | 3.2639 | J21 | 2.9029 |
| J2 | 2.8572 | J12 | 4.9306 | J22 | 6.3269 |
| J3 | 4.2857 | J13 | 5.2084 | J23 | 6.3194 |
| J4 | 2.8572 | J14 | 5.0694 | J24 | 3.1944 |
| J5 | 3.8572 | J15 | 4.5833 | J25 | 7.8155 |
| J6 | 4.9286 | J16 | 1.3889 | J26 | 5.5825 |
| J7 | 1.0714 | J17 | 1.5278 | J27 | 3.4239 |
| J8 | 1 | J18 | 5.5825 | J28 | 1.6375 |
| J9 | 1 | J19 | 6.2524 | J29 | 1.4886 |
| J10 | 4.5139 | J20 | 2.9029 | J30 | 2.0842 |

: Table 6: Example junction demands

## 11.6 Optimized pipe details

The following table gives each pipe's endpoints, length, selected diameter, roughness and classification in the supplied non-telescopic result.

| Pipe | From | To | Length (m) | Diameter (mm) | H-W C | Type |
|---|---|---|---:|---:|---:|---|
| P1 | R1 | J1 | 230 | 350 | 130 | Existing |
| P2 | J1 | J2 | 200 | 200 | 130 | Existing |
| P3 | J2 | J3 | 200 | 125 | 140 | New |
| P4 | J3 | J4 | 220 | 100 | 140 | New |
| P5 | J3 | J6 | 180 | 100 | 140 | New |
| P6 | J6 | J7 | 150 | 100 | 140 | New |
| P7 | J6 | J5 | 220 | 100 | 140 | New |
| P8 | J4 | J5 | 180 | 100 | 140 | New |
| P9 | J5 | J9 | 140 | 100 | 140 | New |
| P10 | J6 | J8 | 140 | 100 | 140 | New |
| P11 | J1 | J10 | 180 | 200 | 130 | Existing |
| P12 | J10 | J11 | 200 | 100 | 140 | New |
| P13 | J10 | J13 | 270 | 125 | 140 | New |
| P14 | J13 | J12 | 200 | 100 | 140 | New |
| P15 | J11 | J12 | 270 | 100 | 140 | New |
| P16 | J12 | J15 | 240 | 100 | 140 | New |
| P17 | J15 | J16 | 200 | 100 | 140 | New |
| P18 | J15 | J17 | 220 | 100 | 140 | New |
| P19 | J13 | J14 | 280 | 100 | 140 | New |
| P20 | J1 | J18 | 300 | 250 | 140 | New |
| P21 | J18 | J19 | 450 | 250 | 140 | New |
| P22 | J19 | J20 | 210 | 100 | 140 | New |
| P23 | J20 | J21 | 180 | 100 | 140 | New |
| P24 | J19 | J22 | 180 | 200 | 140 | New |
| P25 | J22 | J21 | 210 | 100 | 140 | New |
| P26 | J22 | J23 | 180 | 100 | 140 | New |
| P27 | J23 | J24 | 280 | 100 | 140 | New |
| P28 | J22 | J25 | 280 | 200 | 130 | Existing |
| P29 | J25 | J24 | 180 | 100 | 140 | New |
| P30 | J25 | J30 | 280 | 100 | 140 | New |
| P31 | J25 | J26 | 310 | 150 | 140 | New |
| P32 | J26 | J29 | 200 | 100 | 140 | New |
| P33 | J26 | J27 | 240 | 125 | 140 | New |
| P34 | J27 | J28 | 220 | 100 | 140 | New |
| P35 | J14 | J23 | 450 | 100 | 140 | New |

: Table 7: Example optimized pipe details

# 12. Messages and troubleshooting

Messages may include a particular file, pipe ID or detailed cause.

| Message or symptom | What to check |
|---|---|
| `Could not read the file` | Check the INP path, file permissions and that the file is accessible. |
| Compatibility errors on Network | Inspect the listed section, option or topology and correct the source model; see section 13.1. |
| `Select the EPANET 2.2 DLL first.` | Browse to the 64-bit EPANET 2.2 toolkit DLL. |
| `EPANET DLL not found` or a DLL loading/version error | Check the path, 64-bit architecture and EPANET 2.2 version. |
| `No valid pipe set is available` | Create or correct a New set, including currency, rows and matching units. |
| `Confirm the governing demand pattern on the Network tab first.` | Review the displayed peak basis and check the confirmation when required. |
| `Enter the minimum pressure as a number.` | Enter a valid numeric minimum in the displayed units. |
| `Select the diameter of existing pipe ...` | Choose an allowed diameter for the indicated pipe in Existing Pipes. |
| `There are no open New pipes to optimize.` | Assign at least one open New pipe without a forced diameter. |
| `Telescoping is impossible with the assigned catalogs` | S2OGA cannot satisfy a retained upstream/downstream diameter rule with those choices. Revise the assigned sets. |
| `NO FEASIBLE DESIGN FOUND` | Review the network, limits and solver diagnostics; revise inputs or search settings and rerun. No valid optimum has been established. |
| `Could not read or save optimization history` | Check permissions and the history file. Explicit saving of results is separate. |
| `Refusing to overwrite the source INP file.` | Choose a different output path. |
| `Could not export the design` or `Could not save the report` | Check destination, permissions and the detailed error; retry to a different file. |
| `The user manual was not found` | Reinstall with the PDF included in the application package. |
| `Could not open the user manual` | Check the system's PDF viewer and file association. |

: Table 8: Messages and troubleshooting


# 13. Limitations and engineering review

## 13.1 Supported model

* The supported model has exactly one fixed-head reservoir and may contain junctions and pipes.
* Every junction must be reachable from the reservoir through open pipes; isolated network components are rejected.
* Tanks are unsupported. Hydraulic evaluation is demand-driven; pressure-dependent demand parameters are unsupported.
* Water quality and energy information may be retained with warnings but is not evaluated by the optimizer.
* Peak-pattern design uses one global peak factor in a steady-state solve, not a full EPS or time-varying verification.
* S2OGA's telescoping approximation does not guarantee every possible flow path telescopes, especially in loops or under flow reversal.
* The GA is heuristic; feasibility and cost depend on the input model, catalog, constraints, solver and search settings. A feasible result is not a guarantee of a global minimum or regulatory compliance.
* A project file restores saved allocations, selected diameters, hydraulic limits and demand mode. Named pipe sets must remain available in the catalog inventory, and optimization settings must be rechecked after loading.
* Review written INP files and reports independently. The application is provided without warranty; professional judgment remains the user's duty.

## 13.2 Design limitations

- Results depend on input demands, source head, elevations, lengths, status, roughness, minor losses, catalog options/prices, limits, demand basis, and solver behavior.
- Minimum pressure is uniform across junctions. Maximum velocity is optional; blank means no velocity cap.
- Cost covers entered New-pipe unit cost only. Other lifecycle/construction costs are excluded unless included in the catalog amount.
- A feasible result only meets modeled constraints. It does not certify compliance or global optimality. No feasible result does not prove none exists.
- Telescoping uses one baseline-flow direction and a restricted set of source-rooted adjacency constraints; it can omit loop feedback and cannot guarantee global monotonic diameters under later flow reversal.
- Fire flow, transients, water quality, reliability, resilience, constructability, and other unentered criteria are not automatically checked.
- Projects refer to external models and catalogs. Preserve backups and verify restored values.

## 13.3 Independent review

Before adopting a design, a qualified engineer should verify source data, topology, units, demand basis, roughness, catalog prices, and pipe classifications; independently solve the exported model in EPANET 2.2; inspect all pressures, velocities, solver warnings, and selected sizes; carry out required EPS, fire-flow, resilience, water-quality, transient, and other analyses; and confirm quantities, costs, and standards. Retain the original model, project, catalogs, report, seed, software version, and DLL identity.

# 14. Acknowledgements and license

EPANET-OPL uses the EPANET hydraulic toolkit and the Python ecosystem, including PySide6/Qt, NumPy and openpyxl. We acknowledge the respective projects and their contributors. Additional individual acknowledgements remain to be confirmed.

## 14.1 License

EPANET-OPL is licensed under the **GNU General Public License, version 3** (GPL-3.0-only); see the complete `LICENSE` file distributed with the source.
The license permits use, modification and redistribution under its terms, and includes warranty and liability disclaimers. Third-party components have their own licenses and notices. Their redistribution requirements, including those for a future Windows package and EPANET DLL, must be verified before distribution; this manual does not replace the applicable license texts.


# 15. References

The interface and feature descriptions document this EPANET-OPL source revision. These references provide algorithm background and research context, not validation of an individual result.

1. Rossman, L. A., Woo, H., Tryby, M., Shang, F., Janke, R., and Haxton, T. (2020). *EPANET 2.2 User Manual*. U.S. EPA, EPA/600/R-20/133. [Manual PDF](https://www.epa.gov/system/files/documents/2021-07/epanet_users_manual_2.2.0-1.pdf). Style reference for sequential workspace and control descriptions.
2. Holland, J. H. (1975). *Adaptation in Natural and Artificial Systems*. University of Michigan Press; reissued by MIT Press. [MIT Press edition](https://mitpress.mit.edu/9780262581110/adaptation-in-natural-and-artificial-systems/). Foundational treatment of genetic algorithms.
3. Goldberg, D. E. (1989). *Genetic Algorithms in Search, Optimization, and Machine Learning*. Addison-Wesley. ISBN 0-201-15767-5. General reference on representations and genetic operators.
4. Simpson, A. R., Dandy, G. C., and Murphy, L. J. (1994). “Genetic Algorithms Compared to Other Techniques for Pipe Optimization.” *Journal of Water Resources Planning and Management*, 120(4), 423–443. [doi:10.1061/(ASCE)0733-9496(1994)120:4(423)](https://doi.org/10.1061/(ASCE)0733-9496(1994)120:4(423)).
5. Savic, D. A., and Walters, G. A. (1997). “Genetic Algorithms for Least-Cost Design of Water Distribution Networks.” *Journal of Water Resources Planning and Management*, 123(2), 67–77. [doi:10.1061/(ASCE)0733-9496(1997)123:2(67)](https://doi.org/10.1061/(ASCE)0733-9496(1997)123:2(67)).
6. Marchi, A., Dandy, G., Wilkins, A., and Rohrlach, H. (2014). “Methodology for Comparing Evolutionary Algorithms for Optimization of Water Distribution Systems.” *Journal of Water Resources Planning and Management*, 140(1), 22–37. [doi:10.1061/(ASCE)WR.1943-5452.0000321](https://doi.org/10.1061/(ASCE)WR.1943-5452.0000321).
7. Vairavamoorthy, K., and Ali, M. (2005). “Pipe Index Vector: A Method to Improve Genetic-Algorithm-Based Pipe Optimization.” *Journal of Hydraulic Engineering*, 131(12), 1117–1125. [doi:10.1061/(ASCE)0733-9429(2005)131:12(1117)](https://doi.org/10.1061/(ASCE)0733-9429(2005)131:12(1117)).
8. Bhave, P. R., and R. Gupta. (2006). *Analysis of Water Distribution Networks*. New Delhi: Narosa Publishing House; Oxford, UK: Alpha Science International, 2006. ISBN 978-1-84265-359-3.






