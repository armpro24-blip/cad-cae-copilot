"""Fixed script launched in a private FreeCAD GUI process."""

MACRO = r'''
import hashlib
import json
import math
import os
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


def dimensions():
    rows = []
    for obj in doc.Objects:
        driven = {path.lstrip(".") for path, _ in obj.ExpressionEngine}
        for prop in obj.PropertiesList:
            if (obj.getTypeIdOfProperty(prop) != "App::PropertyLength"
                    or prop in driven or "ReadOnly" in obj.getEditorMode(prop)
                    or "Immutable" in obj.getPropertyStatus(prop)):
                continue
            mm = getattr(obj, prop).Value
            if math.isfinite(mm) and mm > 0:
                rows.append(dict(object=obj.Name, property=prop, mm=mm))
    return rows


def validate():
    doc.recompute()
    if not active() or any(not obj.isValid() or "Touched" in obj.State for obj in doc.Objects):
        raise Rejected("Invalid or inactive document")
    tips = [obj.Shape for obj in doc.Objects if not obj.InList and hasattr(obj, "Shape")]
    if not tips or any(shape.isNull() or not shape.isValid() for shape in tips):
        raise Rejected("Invalid final shape")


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
    if not isinstance(data, dict) or data.keys() != {"object", "property", "mm"}:
        raise Rejected("Invalid edit")
    name, prop, mm = data["object"], data["property"], data["mm"]
    if (type(mm) not in (int, float) or not math.isfinite(mm) or mm <= 0
            or not any(row["object"] == name and row["property"] == prop for row in listed)):
        raise Rejected("Invalid dimension")
    if (not active() or observer.changed or doc.HasPendingTransaction
            or Gui.activeDocument().Modified or Path(doc.FileName) != source
            or fingerprint() != initial or dimensions() != listed or revision.exists()):
        raise Rejected("Session changed")
    observer.stop()
    setattr(doc.getObject(name), prop, mm)
    validate()
    staged = Path(tempfile.mkdtemp(dir=root)) / revision.name
    doc.saveAs(str(staged))
    App.closeDocument(doc.Name)
    doc = None
    os.link(staged, revision)  # Atomic, never replace an existing revision.
    staged.unlink()
    doc = App.openDocument(str(revision))
    validate()
    measured = getattr(doc.getObject(name), prop).Value
    if measured != mm:
        raise Rejected("Dimension verification failed")
    return dict(status="completed", document=doc.Name, object=name, property=prop,
                mm=measured, message="Verified revision")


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
    global doc, initial, listed, deadline
    try:
        if not App.GuiUp or App.listDocuments() or request.exists() or revision.exists():
            raise Rejected("Invalid GUI session")
        initial = fingerprint()
        doc = App.openDocument(str(source))
        validate()
        restore_visibility()
        # Only the synchronous setup of our fresh copy precedes this baseline.
        Gui.activeDocument().Modified = False
        Gui.activeDocument().activeView().fitAll()
        listed = dimensions()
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
