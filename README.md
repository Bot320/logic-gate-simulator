# Logic Gate Simulator (GTK4)

Interactive logic gate simulator built with Python, GTK4 and libadwaita (PyGObject + pycairo).

    ./run.sh            # or: python3 -m logicsim [circuit.json]
    python3 -m unittest tests/test_model.py

- Parts: Switch (toggle), Push Button (momentary), LED, AND, OR, NOT, NAND, NOR, XOR, XNOR, BUFFER
- Symbol styles: US (ANSI/IEEE distinctive shapes) and EU (IEC 60617 rectangles); switch in the header bar
- Powered wires and gates glow faintly yellow; lit LEDs glow bright
- Drag from an output pin to an input pin to wire; drag bodies to move; click switches, hold push buttons
- Right-click: delete / set gate input count (2–8); Delete key removes selection
- Ctrl+scroll zooms, drag empty space pans; Ctrl+N/O/S for new/open/save (JSON)
- Comment boxes (coloured, titled) group parts: drag the title bar to move the box with its contents
- Wire checkpoints: double-click a wire to add a point, drag it to re-route, double-click to remove
- Live truth table of all inputs (switches/buttons) and outputs (LEDs), current row highlighted; right-click parts to label them
- Free text boxes and editable tables (double-click a cell; right-click for rows/columns)
- Subtle glow pulses travel along powered wires towards the lamps
- Global snap grid (1/2/4 units, Alt bypasses) from the grid menu; view settings saved in ~/.config/logic-gate-simulator/
- Feedback loops (e.g. SR latches) work; oscillating circuits are flagged in the status bar

Code: `logicsim/model.py` (simulation, no GTK), `logicsim/symbols.py` (cairo symbols), `logicsim/app.py` (UI).

## Install

    ./install.sh              # per-user, into ~/.local (no root)
    ./install.sh --uninstall

Then run `logic-gate-simulator` or open "Logic Gate Simulator" from the app menu.

## Web version

The same simulator runs entirely in the browser (plain JavaScript, no build step, no external requests):
**https://bot320.github.io/logic-gate-simulator/**

Source in `docs/` (served by GitHub Pages). Circuit files are interchangeable with the desktop app.
Run locally with `python3 -m http.server --directory docs` and open http://localhost:8000.
Browser tests: `python3 docs/tests/make_fixtures.py`, then open `/tests/test.html` and `/tests/app_smoke.html`.
