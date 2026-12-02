# pyRevit Find and Replace Tool

An interactive, modeless pyRevit extension designed to search for and replace text across element categories in your Revit model. Compatible with **Revit 2024–2026+** and **IronPython 2.7 / 3.4**.

![Find and Replace Main Interface](docs/images/main_interface.png)

---

## Features

* **Multi-Category & Scope Support**: Target and replace text in Sheet Names, Sheet Numbers, Room Names, Room Numbers, View Names, View Titles, Materials, Text Notes, and Levels. Filter **Text Notes** and **Rooms** by **Entire Model** or **Active View Only**.
* **Modeless Execution**: Floats above Revit using a queued `IExternalEventHandler` to route all Revit API calls and transactions safely to Revit's main thread without blocking other Windows applications.
* **Live Filtering & Visual Diff Previews**: Filters rows as you type, highlights matched text to be removed in **Original Name** (red) and insertions/replacements/prefixes/suffixes in **New Name** (green), and dims unchanged rows.
* **Flexible Text Transformations**: Supports **Match Case**, opt-in **Use Regex** (with backreference support and inline pattern validation), **Add Prefix / Add Suffix**, and a **Case** transform dropdown (`Keep Case`, `UPPERCASE`, `lowercase`, `Title Case`).
* **Bulk Selection & Contextual Navigation**: Single-click checkboxes with a header **Select All / Deselect All** toggle, live row/selection counter, and a right-click context menu to **Select in Revit**, **Show in View**, or **Include / Exclude Selected** rows.
* **Inline Apply Summary**: Displays a dismissible status banner inside the window after applying changes, with an expandable **Details** list whenever any element fails to rename (e.g., duplicate Sheet Number or read-only parameter) — no modal popups.
* **Keyboard Shortcuts**: `Ctrl+F` to focus the Find box, `F5` to refresh from Revit, and `Esc` to close the window.

---

## Installation

You can install this extension directly from this GitHub repository using pyRevit's built-in tools.

1. Open Revit and navigate to the `pyRevit` tab on the ribbon.
2. Click the `pyRevit` drop-down menu (small triangle icon next to "pyRevit") and select `Extensions`.
3. In the Extension Manager window, paste this repository's Git URL into the GIT URL field:
   `https://github.com/burnished-edge/pyRevit-FindAndReplace.git`
4. Provide a name for the tool if prompted, then click `Add and install`.
5. Once the installation completes, close the Extension Manager and click `Reload` in the pyRevit ribbon menu. The new ribbon button panel will generate on your screen.

---

## Keeping the Tool Updated

Because the extension is linked directly to GitHub via pyRevit, applying future updates requires the following steps whenever a new version or bug fix is pushed to this repository:

1. Click the `pyRevit` drop-down menu (small triangle icon next to "pyRevit") and select `Update`. pyRevit will pull the latest source code from GitHub and apply the changes.

---

## How To Use

1. Click the **Find & Replace** button on your ribbon panel to launch the floating dashboard.
2. Select your target category using the radio buttons at the top of the window (e.g., Sheet Names, Room Names, Text Notes). For Text Notes and Rooms, you can also switch **Scope** between **Entire Model** and **Active View Only**.
3. Type your search string into the **Find** field to filter matching elements in real time.
4. Type your replacement string into **Replace With** (or leave it blank to remove matches), and optionally set **Add Prefix**, **Add Suffix**, **Match Case**, **Use Regex**, or a **Case** transform.

![Live Text Preview Feature](docs/images/live_preview.png)

5. *(Optional)* Use the header checkbox or individual row checkboxes to control which elements are included, or right-click selected rows to **Select in Revit**, **Show in View**, or bulk **Include / Exclude Selected**.

![Right-Click Context Menu](docs/images/context_menu.png)

6. Click **Apply Changes** to commit the checked updates to the Revit model. An inline summary banner confirms how many elements were updated and lets you expand **Details** if any elements could not be modified.

![Inline Apply Summary Banner](docs/images/inline_summary.png)
