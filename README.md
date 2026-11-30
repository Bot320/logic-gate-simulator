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
- Feedback loops (e.g. SR latches) work; oscillating circuits are flagged in the status bar

Code: `logicsim/model.py` (simulation, no GTK), `logicsim/symbols.py` (cairo symbols), `logicsim/app.py` (UI).

## Install

    ./install.sh              # per-user, into ~/.local (no root)
    ./install.sh --uninstall

Then run `logic-gate-simulator` or open "Logic Gate Simulator" from the app menu.
