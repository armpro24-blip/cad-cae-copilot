"""Fixed script launched in a private FreeCAD GUI process."""

MACRO = r'''
import hashlib
import json
import math
import os
import re
from pathlib import Path
import tempfile
import time
import xml.etree.ElementTree as ET
import zipfile

import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtCore, QtWidgets

root = Path.cwd()
source = root / "input.FCStd"
revision = root / "revision.FCStd"
request = root / "edit.json"
doc = None


class Rejected(Exception):
    pass


def publish(name, **data):
    tmp = root / (name + ".tmp")
    with tmp.open("x", encoding="utf-8") as stream:
        json.dump(data, stream, allow_nan=False)
    tmp.replace(root / (name + ".json"))


def active():
    gui = Gui.activeDocument()
    return (len(App.listDocuments()) == 1 and App.ActiveDocument == doc
            and gui and gui.Document == doc and gui.activeView())


def writable(obj, prop):
    return ("ReadOnly" not in obj.getEditorMode(prop)
            and "Immutable" not in obj.getPropertyStatus(prop))


def sheet_dimensions(sheet, rows, expressions, values):
    # Keep every formula, alias and unrelated configuration cell intact.
    cells = {a: (sheet.getAlias(a), sheet.getContents(a)) for a in sheet.getNonEmptyCells()}
    for address, (alias, content) in cells.items():
        key = sheet.Name, "cells." + address
        expressions[key] = alias
        values[key] = content
    if not writable(sheet, "cells"):
        return
    for address, (alias, content) in cells.items():
        if not alias:
            continue
        ref = re.fullmatch(r"=\.?([A-Z]+[1-9][0-9]*)", content)
        source = ref[1] if ref else address
        raw = cells.get(source, (None, ""))[1]
        literal = re.fullmatch(r"=([0-9]+(?:\.[0-9]+)?) mm", raw)
        if literal:
            quantity = sheet.get(source)
            if (getattr(quantity, "Unit", None) != App.Units.Quantity("1 mm").Unit
                    or quantity.Value != float(literal[1])):
                continue
            mm = quantity.Value
        elif re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", raw):
            mm = float(raw)
        else:
            continue
        if not math.isfinite(mm) or mm <= 0:
            continue
        # A plain number is not necessarily a length. Require a direct
        # dimensional consumer, never infer units from a heading or alias.
        names = {sheet.Name + "." + alias, "<<" + sheet.Label + ">>." + alias}
        # Typed lengths can feed arithmetic (e.g. pitch / 2). Report
        # matching references as hints, never evaluate or invert the formula.
        token = re.compile(r"(?<![\w.])(?:" + "|".join(map(re.escape, names)) + r")(?!\w)") if literal else None
        uses = []
        for obj in sheet.InList:
            for path, expr in obj.ExpressionEngine:
                if token:
                    if token.search(expr):
                        uses.append(obj.Name + "." + path.lstrip("."))
                    continue
                if expr not in names:
                    continue
                path = path.lstrip(".")
                match = re.fullmatch(r"Constraints\[([0-9]+)\]", path)
                if match and obj.isDerivedFrom("Sketcher::SketchObject"):
                    c = obj.Constraints[int(match[1])]
                    if c.Type not in LENGTHS or not c.Driving or not c.IsActive or c.Value != mm:
                        continue
                elif (path not in obj.PropertiesList or obj.getTypeIdOfProperty(path) != "App::PropertyLength"
                      or getattr(obj, path).Value != mm):
                    continue
                uses.append(obj.Name + "." + path)
        if uses:
            rows.append(dict(object=sheet.Name, property="cells." + source, mm=mm,
                             kind="Spreadsheet", name=alias, via=address, drives=uses))


LENGTHS = {"Distance", "DistanceX", "DistanceY", "Diameter", "Radius"}


def snapshot():
    rows = []
    expressions = {}
    values = {}
    for obj in doc.Objects:
        if obj.TypeId == "Spreadsheet::Sheet":
            sheet_dimensions(obj, rows, expressions, values)
        driven = {path.lstrip("."): expr for path, expr in obj.ExpressionEngine}
        expressions[obj.Name] = driven
        for prop in obj.PropertiesList:
            if (obj.getTypeIdOfProperty(prop) != "App::PropertyLength"
                    or prop in driven or not writable(obj, prop)):
                continue
            mm = getattr(obj, prop).Value
            values[obj.Name, prop] = mm
            if math.isfinite(mm) and mm > 0:
                rows.append(dict(object=obj.Name, property=prop, mm=mm))
        if not obj.isDerivedFrom("Sketcher::SketchObject"):
            continue
        constraints = obj.Constraints
        blocked = {c.First for c in constraints if c.Type == "Block" and c.IsActive}
        for i, c in enumerate(constraints):
            prop = f"Constraints[{i}]"
            if (not c.Driving or prop in driven
                    or (c.Name and "Constraints." + c.Name in driven)):
                continue
            values[obj.Name, prop] = c.Value
            if (c.Type not in LENGTHS
                    or not c.IsActive or c.InVirtualSpace or not writable(obj, "Constraints")
                    or blocked.intersection((c.First, c.Second, c.Third))
                    or not math.isfinite(c.Value) or c.Value <= 0):
                continue
            row = dict(object=obj.Name, property=prop, mm=c.Value, kind=c.Type, label=obj.Label)
            if c.Name:
                row["name"] = c.Name
            rows.append(row)
    return rows, expressions, values


def validate(expected=None, changes=None):
    doc.recompute()
    for obj in doc.Objects:
        if obj.isDerivedFrom("Sketcher::SketchObject") and obj.solve() != 0:
            raise Rejected("Sketch solver failed")
    if not active() or any(not obj.isValid() or "Touched" in obj.State for obj in doc.Objects):
        raise Rejected("Invalid or inactive document")
    tips = [obj.Shape for obj in doc.Objects if not obj.InList and hasattr(obj, "Shape")]
    if not tips or any(shape.isNull() or not shape.isValid() for shape in tips):
        raise Rejected("Invalid final shape")
    if expected is not None:
        rows, expressions, values = snapshot()
        if (expressions, values) != expected:
            raise Rejected("Dimension verification failed")
        actual = {(r["object"], r["property"]): r["mm"] for r in rows}
        if any(actual.get(key) != mm for key, mm in changes.items()):
            raise Rejected("Driving length did not update")


class Observer:
    changed = False
    watching = False

    def stop(self):
        if self.watching:
            App.removeDocumentObserver(self)
            self.watching = False
            if active() and Gui.activeDocument().Modified:
                self.changed = True

    def slotChangedObject(self, *args):
        self.changed = True

    slotCreatedObject = slotDeletedObject = slotChangedObject
    slotCreatedDocument = slotDeletedDocument = slotChangedObject


observer = Observer()
timer = QtCore.QTimer()


def finish(**result):
    timer.stop()
    observer.stop()
    try:
        publish("done", **result)
    finally:
        if doc and not observer.changed and active() and not doc.HasPendingTransaction:
            App.closeDocument(doc.Name)
        if not App.listDocuments():
            QtWidgets.QApplication.closeAllWindows()


def fingerprint():
    return source.stat().st_mtime_ns, hashlib.sha256(source.read_bytes()).digest()


def unique_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise Rejected("Duplicate edit field")
    return fields


def edit():
    global doc
    data = json.loads(request.read_text(encoding="utf-8"), object_pairs_hook=unique_fields)
    batch = isinstance(data, dict) and data.keys() == {"changes"}
    changes = data["changes"] if batch else [data]
    if not isinstance(changes, list) or not 1 <= len(changes) <= 12:
        raise Rejected("Invalid edit")
    available = {(row["object"], row["property"]) for row in listed}
    updates = {}
    for change in changes:
        if not isinstance(change, dict) or change.keys() != {"object", "property", "mm"}:
            raise Rejected("Invalid edit")
        key = change["object"], change["property"]
        mm = change["mm"]
        if (not all(isinstance(k, str) for k in key) or key not in available or key in updates
                or type(mm) not in (int, float) or not math.isfinite(mm) or mm <= 0):
            raise Rejected("Invalid dimension")
        updates[key] = mm
    if (not active() or observer.changed or doc.HasPendingTransaction
            or Gui.activeDocument().Modified or Path(doc.FileName) != source
            or fingerprint() != initial or snapshot() != baseline or revision.exists()):
        raise Rejected("Session changed")
    observer.stop()
    expected = baseline[1], {**baseline[2], **updates}
    for (name, prop), mm in updates.items():
        obj = doc.getObject(name)
        if prop.startswith("cells."):
            address = prop.removeprefix("cells.")
            unit = " mm" if baseline[2][name, prop].endswith(" mm") else ""
            obj.set(address, str(mm) + unit)
            expected[1][name, prop] = obj.getContents(address)
        elif prop.startswith("Constraints["):
            obj.setDatum(int(prop[12:-1]), mm)
        else:
            setattr(obj, prop, mm)
    validate(expected, updates)
    staged = Path(tempfile.mkdtemp(dir=root)) / revision.name
    doc.saveAs(str(staged))
    App.closeDocument(doc.Name)
    doc = None
    doc = App.openDocument(str(staged))
    validate(expected, updates)
    os.link(staged, revision)  # Publish only a verified revision, never replace.
    staged.unlink()
    result = {"changes": changes} if batch else data
    return dict(status="completed", document=doc.Name, message="Verified revision", **result)


def poll():
    try:
        if (root / "stop.json").exists() or time.monotonic() >= deadline:
            raise Rejected("Session stopped")
        if not request.exists():
            return
        timer.stop()
        result = edit()
    except Rejected as exc:
        result = dict(status="error", message=str(exc))
    except Exception:
        result = dict(status="error", message="Edit failed")
    finish(**result)


def restore_visibility():
    # A headless document has no GUI view providers. The desktop can hide
    # every feature on first open, including the finished solid.
    with zipfile.ZipFile(source) as archive:
        if "GuiDocument.xml" in archive.namelist():
            return
        tree = ET.fromstring(archive.read("Document.xml"))
    for entry in tree.iterfind("ObjectData/Object"):
        flag = entry.find("Properties/Property[@name='Visibility']/Bool")
        if flag is not None:
            doc.getObject(entry.get("name")).ViewObject.Visibility = flag.get("value") == "true"


def start():
    global doc, initial, baseline, listed, deadline
    try:
        if not App.GuiUp or App.listDocuments() or request.exists() or revision.exists():
            raise Rejected("Invalid GUI session")
        initial = fingerprint()
        doc = App.openDocument(str(source))
        if any(o.TypeId == "Spreadsheet::Sheet" for o in doc.Objects):
            stored = [(o, o.Shape.Volume) for o in doc.Objects
                      if not o.InList and hasattr(o, "Shape") and o.Shape.Solids]
            validate()
            if not stored or any(not math.isclose(o.Shape.Volume, v, rel_tol=1e-8, abs_tol=1e-6)
                                 for o, v in stored):
                raise Rejected("Cannot confirm original solid volume after spreadsheet recompute")
        else:
            validate()
        restore_visibility()
        # Only the synchronous setup of our fresh copy precedes this baseline.
        Gui.activeDocument().Modified = False
        Gui.activeDocument().activeView().fitAll()
        baseline = snapshot()
        listed = baseline[0]
        App.addDocumentObserver(observer)
        observer.watching = True
        deadline = time.monotonic() + 300
        timer.timeout.connect(poll)
        timer.start(150)
        publish("ready", status="ready", gui=True, version=".".join(App.Version()[:3]),
                document=doc.Name, dimensions=listed)
    except Rejected as exc:
        finish(status="error", message=str(exc))
    except Exception:
        finish(status="error", message="Could not open document")


if App.GuiUp:
    QtCore.QTimer.singleShot(0, start)
else:
    publish("done", status="error", message="Desktop GUI required")
'''
