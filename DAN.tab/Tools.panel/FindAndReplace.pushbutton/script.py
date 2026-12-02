# Keep the Python runtime alive so modeless events and imports stay active
__persistentengine__ = True

import collections
import re
import threading

import clr

clr.AddReference('System')
clr.AddReference('PresentationCore')
clr.AddReference('PresentationFramework')
clr.AddReference('WindowsBase')

from System import Action, TimeSpan
from System.Collections.Generic import List
from System.Collections.ObjectModel import ObservableCollection
from System.ComponentModel import INotifyPropertyChanged, PropertyChangedEventArgs
from System.Diagnostics import Process
from System.Windows import Application, FontWeights, LogicalTreeHelper, Visibility
from System.Windows.Controls import DataGridRow
from System.Windows.Documents import Run
from System.Windows.Input import Key, Keyboard, ModifierKeys
from System.Windows.Interop import WindowInteropHelper
from System.Windows.Media import BrushConverter, Visual, VisualTreeHelper
from System.Windows.Threading import DispatcherTimer

from Autodesk.Revit.UI import ExternalEvent, IExternalEventHandler
from pyrevit import DB, HOST_APP
from pyrevit.forms import WPFWindow


_WINDOW_PROP_KEY = "DAN_FindAndReplace_WindowInstance"
_VIEW_SCOPED_CATEGORIES = ("Text Notes", "Room Names", "Room Numbers")
_NON_GRAPHICAL_CATEGORIES = ("Materials", "View Names", "View Titles", "Sheet Names", "Sheet Numbers")

try:
    _TEXT_TYPE = unicode  # IronPython 2.7
except NameError:
    _TEXT_TYPE = str  # IronPython 3 / Python 3


def to_text(value):
    """Safely convert any value to a Unicode string in both Python 2.7 and 3.x."""
    if value is None:
        return u""
    if isinstance(value, _TEXT_TYPE):
        return value
    try:
        return _TEXT_TYPE(value)
    except Exception:
        return u"{0}".format(value)


def make_brush(hex_color):
    brush = BrushConverter().ConvertFromString(hex_color)
    if brush.CanFreeze:
        brush.Freeze()
    return brush


def format_elevation(doc, elevation):
    """Format level elevation using the project's display units (Revit 2022-2026+)."""
    try:
        return DB.UnitFormatUtils.Format(
            doc.GetUnits(),
            DB.SpecTypeId.Length,
            elevation,
            False
        )
    except Exception:
        return to_text(round(elevation, 2))


def is_internal_view(view):
    """Filter out templates and internal browser/system views."""
    if view.IsTemplate:
        return True
    try:
        if view.ViewType in (
            DB.ViewType.ProjectBrowser,
            DB.ViewType.SystemBrowser,
            DB.ViewType.Undefined,
            DB.ViewType.Internal,
        ):
            return True
    except Exception:
        pass
    return False


class ElementRow(INotifyPropertyChanged):
    """Data-binding model for a single row in the WPF DataGrid (no UIElements stored)."""

    def __init__(self, element, ref_val, original_val, param_to_set, trailing_cr=False):
        self._property_changed_handlers = []
        self.Element = element
        self.ElementId = element.Id
        self.ParamToSet = param_to_set
        self.TrailingCR = trailing_cr
        self.Reference = to_text(ref_val)
        self.OriginalName = to_text(original_val)
        self._new_name = self.OriginalName
        self._include = False
        self.HasChange = False
        self.OriginalSegments = [("normal", self.OriginalName)]
        self.NewSegments = [("normal", self.OriginalName)]

    def add_PropertyChanged(self, handler):
        self._property_changed_handlers.append(handler)

    def remove_PropertyChanged(self, handler):
        if handler in self._property_changed_handlers:
            self._property_changed_handlers.remove(handler)

    def _notify(self, prop_name):
        args = PropertyChangedEventArgs(prop_name)
        for handler in list(self._property_changed_handlers):
            handler(self, args)

    @property
    def NewName(self):
        return self._new_name

    @NewName.setter
    def NewName(self, value):
        if self._new_name != value:
            self._new_name = value
            self._notify("NewName")

    @property
    def Include(self):
        return self._include

    @Include.setter
    def Include(self, value):
        bool_val = bool(value)
        if self._include != bool_val:
            self._include = bool_val
            self._notify("Include")


class WindowActionHandler(IExternalEventHandler):
    """Executes queued Revit API actions safely on the Revit main thread."""

    def __init__(self, window_instance):
        self.window = window_instance
        self._queue = collections.deque()
        self._lock = threading.Lock()

    def enqueue(self, action_name, payload=None):
        with self._lock:
            # Coalesce duplicate refresh requests
            if action_name == "refresh" and any(a == "refresh" for a, _ in self._queue):
                return
            self._queue.append((action_name, payload))

    def Execute(self, app):
        while True:
            with self._lock:
                if not self._queue:
                    break
                action_name, payload = self._queue.popleft()

            try:
                uidoc = app.ActiveUIDocument if app else None
                doc = uidoc.Document if uidoc else None
                if doc is None:
                    self.window.dispatch_banner(
                        "warning",
                        u"No active Revit document is open."
                    )
                    continue

                if action_name == "refresh":
                    self.window.execute_refresh(doc, uidoc)
                elif action_name == "apply":
                    self.window.execute_apply(doc, uidoc, payload)
                elif action_name == "select":
                    self.window.execute_select(uidoc, payload)
                elif action_name == "show":
                    self.window.execute_show(uidoc, payload)
            except Exception as ex:
                self.window.dispatch_banner(
                    "error",
                    u"Revit action failed: {0}".format(to_text(ex))
                )

    def GetName(self):
        return "FindReplaceUniversalHandler"


class FindReplaceWindow(WPFWindow):

    def __init__(self, xaml_file_name):
        self._is_initializing = True
        self._is_updating_select_all = False
        self._select_all_cb = None
        self._banner_details_expanded = False
        self._last_banner_was_regex_error = False

        self.all_rows = []
        self.current_category = u"Sheet Names"
        self.current_scope = u"Entire Model"

        # Pre-frozen brushes for rich-text diff and inline status banner
        self._brushes = {
            "normal_fg": make_brush("#1F2937"),
            "muted_fg": make_brush("#94A3B8"),
            "removed_fg": make_brush("#B3261E"),
            "removed_bg": make_brush("#FCE8E6"),
            "added_fg": make_brush("#137333"),
            "added_bg": make_brush("#E6F4EA"),
            "success_bg": make_brush("#E6F4EA"),
            "success_border": make_brush("#A8DAB5"),
            "success_fg": make_brush("#137333"),
            "warning_bg": make_brush("#FEF7E0"),
            "warning_border": make_brush("#FDD663"),
            "warning_fg": make_brush("#8D5B00"),
            "error_bg": make_brush("#FCE8E6"),
            "error_border": make_brush("#F6AEA9"),
            "error_fg": make_brush("#B3261E"),
            "info_bg": make_brush("#E8F0FE"),
            "info_border": make_brush("#AECBFA"),
            "info_fg": make_brush("#1967D2"),
        }

        WPFWindow.__init__(self, xaml_file_name)

        # Keep window floating above Revit without blocking other Windows apps
        try:
            owner_handle = getattr(HOST_APP, "proc_window", None)
            if not owner_handle:
                owner_handle = Process.GetCurrentProcess().MainWindowHandle
            if owner_handle:
                WindowInteropHelper(self).Owner = owner_handle
        except Exception:
            pass

        # Debounce timer for responsive typing
        self.debounce_timer = DispatcherTimer()
        self.debounce_timer.Interval = TimeSpan.FromMilliseconds(180)
        self.debounce_timer.Tick += self.on_debounce_tick

        self.action_handler = WindowActionHandler(self)
        self.ext_event = ExternalEvent.Create(self.action_handler)

        self._update_scope_control_state()
        self._is_initializing = False

        # Initial load runs synchronously on the Revit thread during command startup
        uidoc = self._get_initial_uidoc()
        doc = uidoc.Document if uidoc else None
        if doc is not None:
            self.execute_refresh(doc, uidoc)
        else:
            self.show_banner("warning", u"No active Revit document is open.")

    def _get_initial_uidoc(self):
        try:
            return HOST_APP.uidoc
        except Exception:
            return None

    def _raise_action(self, action_name, payload=None):
        if hasattr(self, "action_handler") and hasattr(self, "ext_event"):
            self.action_handler.enqueue(action_name, payload)
            self.ext_event.Raise()

    def _update_scope_control_state(self):
        supports_view_scope = self.current_category in _VIEW_SCOPED_CATEGORIES
        self.cmbScope.IsEnabled = supports_view_scope
        if not supports_view_scope and self.cmbScope.SelectedIndex != 0:
            prev_init = self._is_initializing
            self._is_initializing = True
            self.cmbScope.SelectedIndex = 0
            self.current_scope = u"Entire Model"
            self._is_initializing = prev_init

    # ==========================================================
    # REVIT API EXECUTION METHODS (Run on Revit Main Thread)
    # ==========================================================
    def _make_collector(self, doc, uidoc, category):
        use_active_view = (
            self.current_scope == u"Active View Only"
            and category in _VIEW_SCOPED_CATEGORIES
        )
        if use_active_view:
            active_view = uidoc.ActiveView if uidoc else doc.ActiveView
            if active_view is not None:
                return DB.FilteredElementCollector(doc, active_view.Id)
        return DB.FilteredElementCollector(doc)

    def execute_refresh(self, doc, uidoc):
        temp_rows = []
        category = self.current_category
        collector = self._make_collector(doc, uidoc, category)

        if category == u"Sheet Names":
            for sheet in collector.OfCategory(DB.BuiltInCategory.OST_Sheets).WhereElementIsNotElementType():
                temp_rows.append(
                    ElementRow(sheet, sheet.SheetNumber, sheet.Name, DB.BuiltInParameter.SHEET_NAME)
                )

        elif category == u"Sheet Numbers":
            for sheet in collector.OfCategory(DB.BuiltInCategory.OST_Sheets).WhereElementIsNotElementType():
                temp_rows.append(
                    ElementRow(sheet, sheet.Name, sheet.SheetNumber, DB.BuiltInParameter.SHEET_NUMBER)
                )

        elif category == u"Room Names":
            for room in collector.OfCategory(DB.BuiltInCategory.OST_Rooms).WhereElementIsNotElementType():
                r_num = room.get_Parameter(DB.BuiltInParameter.ROOM_NUMBER)
                r_num_val = r_num.AsString() if r_num else u""
                r_name = room.get_Parameter(DB.BuiltInParameter.ROOM_NAME)
                r_name_val = r_name.AsString() if r_name else u""
                temp_rows.append(
                    ElementRow(room, r_num_val, r_name_val, DB.BuiltInParameter.ROOM_NAME)
                )

        elif category == u"Room Numbers":
            for room in collector.OfCategory(DB.BuiltInCategory.OST_Rooms).WhereElementIsNotElementType():
                r_num = room.get_Parameter(DB.BuiltInParameter.ROOM_NUMBER)
                r_num_val = r_num.AsString() if r_num else u""
                r_name = room.get_Parameter(DB.BuiltInParameter.ROOM_NAME)
                r_name_val = r_name.AsString() if r_name else u""
                temp_rows.append(
                    ElementRow(room, r_name_val, r_num_val, DB.BuiltInParameter.ROOM_NUMBER)
                )

        elif category == u"View Names":
            for view in collector.OfCategory(DB.BuiltInCategory.OST_Views).WhereElementIsNotElementType():
                if not is_internal_view(view):
                    temp_rows.append(
                        ElementRow(view, view.ViewType, view.Name, DB.BuiltInParameter.VIEW_NAME)
                    )

        elif category == u"View Titles":
            for view in collector.OfCategory(DB.BuiltInCategory.OST_Views).WhereElementIsNotElementType():
                if not is_internal_view(view):
                    title_param = view.get_Parameter(DB.BuiltInParameter.VIEW_DESCRIPTION)
                    title_val = title_param.AsString() if title_param else u""
                    temp_rows.append(
                        ElementRow(view, view.Name, title_val, DB.BuiltInParameter.VIEW_DESCRIPTION)
                    )

        elif category == u"Materials":
            for mat in collector.OfCategory(DB.BuiltInCategory.OST_Materials).WhereElementIsNotElementType():
                temp_rows.append(
                    ElementRow(mat, mat.MaterialClass, mat.Name, "ELEMENT_NAME")
                )

        elif category == u"Text Notes":
            for text_note in collector.OfCategory(DB.BuiltInCategory.OST_TextNotes).WhereElementIsNotElementType():
                owner_view = None
                if text_note.OwnerViewId != DB.ElementId.InvalidElementId:
                    owner_view = doc.GetElement(text_note.OwnerViewId)
                view_name = owner_view.Name if owner_view is not None else u"Unknown View"
                raw_text = to_text(text_note.Text)
                has_trailing_cr = raw_text.endswith(u"\r")
                clean_text = raw_text[:-1] if has_trailing_cr else raw_text
                temp_rows.append(
                    ElementRow(
                        text_note,
                        view_name,
                        clean_text,
                        "TEXT_NOTE_TEXT",
                        trailing_cr=has_trailing_cr,
                    )
                )

        elif category == u"Levels":
            for level in collector.OfCategory(DB.BuiltInCategory.OST_Levels).WhereElementIsNotElementType():
                elev_str = format_elevation(doc, level.Elevation)
                temp_rows.append(
                    ElementRow(level, elev_str, level.Name, "ELEMENT_NAME")
                )

        self.all_rows = temp_rows
        if self.Dispatcher.CheckAccess():
            self.update_preview()
        else:
            self.Dispatcher.Invoke(Action(self.update_preview))

    def execute_select(self, uidoc, element_ids):
        if not element_ids:
            return
        try:
            id_list = List[DB.ElementId]()
            for eid in element_ids:
                id_list.Add(eid)
            uidoc.Selection.SetElementIds(id_list)
        except Exception as ex:
            self.dispatch_banner(
                "warning",
                u"Could not select element(s): {0}".format(to_text(ex))
            )

    def execute_show(self, uidoc, element_ids):
        if not element_ids:
            return
        if self.current_category in _NON_GRAPHICAL_CATEGORIES:
            self.dispatch_banner(
                "info",
                u"{0} cannot be shown in a graphical view. Use 'Select in Revit' instead.".format(
                    self.current_category
                )
            )
            return
        try:
            id_list = List[DB.ElementId]()
            for eid in element_ids:
                id_list.Add(eid)
            uidoc.ShowElements(id_list)
        except Exception as ex:
            self.dispatch_banner(
                "warning",
                u"Could not show element(s) in the active view: {0}".format(to_text(ex))
            )

    def execute_apply(self, doc, uidoc, rows_to_process):
        if not rows_to_process:
            self.Dispatcher.Invoke(Action(self._enable_apply_button))
            return

        total = len(rows_to_process)
        success_count = 0
        failures = []

        transaction = DB.Transaction(doc, "Find and Replace")
        try:
            transaction.Start()
            for row in rows_to_process:
                try:
                    element = doc.GetElement(row.ElementId)
                    if element is None:
                        failures.append(u"{0}: Element no longer exists in the model.".format(row.OriginalName))
                        continue

                    if row.ParamToSet == "ELEMENT_NAME":
                        element.Name = row.NewName
                        success_count += 1
                    elif row.ParamToSet == "TEXT_NOTE_TEXT":
                        target_text = row.NewName + (u"\r" if row.TrailingCR else u"")
                        element.Text = target_text
                        success_count += 1
                    else:
                        param = element.get_Parameter(row.ParamToSet)
                        if param is None:
                            failures.append(u"{0}: Target parameter not found.".format(row.OriginalName))
                        elif param.IsReadOnly:
                            failures.append(u"{0}: Parameter is read-only.".format(row.OriginalName))
                        else:
                            param.Set(row.NewName)
                            success_count += 1
                except Exception as ex:
                    failures.append(u"{0} -> {1}: {2}".format(row.OriginalName, row.NewName, to_text(ex)))

            transaction.Commit()
        except Exception as ex:
            if transaction.HasStarted() and not transaction.HasEnded():
                transaction.RollBack()
            failures.append(u"Transaction error: {0}".format(to_text(ex)))
            success_count = 0

        if not failures:
            self.dispatch_banner(
                "success",
                u"Updated {0} {1}.".format(
                    success_count,
                    u"element" if success_count == 1 else u"elements"
                )
            )
        elif success_count > 0:
            self.dispatch_banner(
                "warning",
                u"Updated {0} of {1} elements · {2} failed.".format(
                    success_count, total, len(failures)
                ),
                details=u"\n".join(failures)
            )
        else:
            self.dispatch_banner(
                "error",
                u"Failed to update {0} {1}.".format(
                    len(failures),
                    u"element" if len(failures) == 1 else u"elements"
                ),
                details=u"\n".join(failures)
            )

        self.Dispatcher.Invoke(Action(self._enable_apply_button))
        self.execute_refresh(doc, uidoc)

    # ==========================================================
    # UI HELPER METHODS (Run on WPF Thread)
    # ==========================================================
    def _enable_apply_button(self):
        self.btnApply.IsEnabled = True

    def dispatch_banner(self, level, message, details=None):
        def _show():
            self.show_banner(level, message, details)
        if self.Dispatcher.CheckAccess():
            _show()
        else:
            self.Dispatcher.Invoke(Action(_show))

    def show_banner(self, level, message, details=None, is_regex_error=False):
        self._last_banner_was_regex_error = is_regex_error
        self.bannerBorder.Background = self._brushes[level + "_bg"]
        self.bannerBorder.BorderBrush = self._brushes[level + "_border"]
        self.bannerText.Foreground = self._brushes[level + "_fg"]
        self.bannerText.Text = message

        if details:
            self.bannerDetailsText.Text = details
            self.btnBannerDetails.Visibility = Visibility.Visible
            self.btnBannerDetails.Foreground = self._brushes[level + "_fg"]
            self.btnBannerDetails.Content = u"Details \u25BE"
            self.bannerDetailsScroll.Visibility = Visibility.Collapsed
            self._banner_details_expanded = False
        else:
            self.bannerDetailsText.Text = u""
            self.btnBannerDetails.Visibility = Visibility.Collapsed
            self.bannerDetailsScroll.Visibility = Visibility.Collapsed
            self._banner_details_expanded = False

        self.btnBannerClose.Foreground = self._brushes[level + "_fg"]
        self.bannerBorder.Visibility = Visibility.Visible

    def hide_banner(self):
        self.bannerBorder.Visibility = Visibility.Collapsed
        self.bannerDetailsScroll.Visibility = Visibility.Collapsed
        self._banner_details_expanded = False
        self._last_banner_was_regex_error = False

    def _get_case_mode(self):
        item = self.cmbCaseMode.SelectedItem
        return to_text(item.Content) if item is not None else u"Keep Case"

    def _apply_case(self, text, case_mode):
        if case_mode == u"UPPERCASE":
            return text.upper()
        if case_mode == u"lowercase":
            return text.lower()
        if case_mode == u"Title Case":
            return text.title()
        return text

    def _populate_textblock(self, tb, segments, muted=False):
        tb.Inlines.Clear()
        if not segments:
            return
        for style_tag, text in segments:
            if not text:
                continue
            run = Run(text)
            if style_tag == "removed":
                run.Foreground = self._brushes["removed_fg"]
                run.Background = self._brushes["removed_bg"]
            elif style_tag == "added":
                run.Foreground = self._brushes["added_fg"]
                run.Background = self._brushes["added_bg"]
                run.FontWeight = FontWeights.SemiBold
            else:
                run.Foreground = self._brushes["muted_fg"] if muted else self._brushes["normal_fg"]
            tb.Inlines.Add(run)

    def _update_status_and_header(self):
        items = self.dataGrid.ItemsSource
        shown_count = len(items) if items is not None else 0
        total_count = len(self.all_rows)
        selected_count = sum(1 for r in items if r.Include) if items is not None else 0

        self.txtStatus.Text = u"Showing {0} of {1} {2} \u00B7 {3} selected to change".format(
            shown_count, total_count, self.current_category, selected_count
        )

        if self._select_all_cb is not None:
            self._is_updating_select_all = True
            try:
                if shown_count == 0 or selected_count == 0:
                    self._select_all_cb.IsChecked = False
                elif selected_count == shown_count:
                    self._select_all_cb.IsChecked = True
                else:
                    self._select_all_cb.IsChecked = None
            finally:
                self._is_updating_select_all = False

    def update_preview(self):
        find_text = to_text(self.txtFind.Text)
        replace_text = to_text(self.txtReplace.Text)
        prefix = to_text(self.txtPrefix.Text)
        suffix = to_text(self.txtSuffix.Text)
        case_sensitive = bool(self.chkCaseSensitive.IsChecked)
        use_regex = bool(self.chkRegex.IsChecked)
        case_mode = self._get_case_mode()

        pattern = None
        if find_text:
            flags = 0 if case_sensitive else re.IGNORECASE
            raw_pattern = find_text if use_regex else re.escape(find_text)
            try:
                pattern = re.compile(raw_pattern, flags)
            except re.error as err:
                self.show_banner(
                    "error",
                    u"Invalid regex pattern: {0}".format(to_text(err)),
                    is_regex_error=True
                )
                return

        if self._last_banner_was_regex_error:
            self.hide_banner()

        display_list = ObservableCollection[object]()

        for row in self.all_rows:
            orig = row.OriginalName

            if pattern is not None:
                matches = list(pattern.finditer(orig))
                if not matches:
                    continue
            else:
                matches = []

            # Build Original Name diff segments
            orig_segments = []
            if matches:
                last_idx = 0
                for match in matches:
                    if match.start() > last_idx:
                        orig_segments.append(("normal", orig[last_idx:match.start()]))
                    if match.end() > match.start():
                        orig_segments.append(("removed", orig[match.start():match.end()]))
                    last_idx = match.end()
                if last_idx < len(orig):
                    orig_segments.append(("normal", orig[last_idx:]))
            else:
                orig_segments.append(("normal", orig))

            # Build New Name text and diff segments
            raw_new_segments = []
            if prefix:
                raw_new_segments.append(("added", prefix))

            if matches:
                last_idx = 0
                for match in matches:
                    if match.start() > last_idx:
                        raw_new_segments.append(("normal", orig[last_idx:match.start()]))
                    if use_regex:
                        try:
                            expanded = match.expand(replace_text)
                        except re.error as err:
                            self.show_banner(
                                "error",
                                u"Invalid regex replacement: {0}".format(to_text(err)),
                                is_regex_error=True
                            )
                            return
                    else:
                        expanded = replace_text
                    if expanded:
                        raw_new_segments.append(("added", expanded))
                    last_idx = match.end()
                if last_idx < len(orig):
                    raw_new_segments.append(("normal", orig[last_idx:]))
            else:
                raw_new_segments.append(("normal", orig))

            if suffix:
                raw_new_segments.append(("added", suffix))

            raw_full_new = u"".join(text for _, text in raw_new_segments)
            final_new = self._apply_case(raw_full_new, case_mode)

            # Project case transformation onto segments so preview matches NewName exactly
            new_segments = []
            if len(final_new) == len(raw_full_new):
                cursor = 0
                for tag, text in raw_new_segments:
                    seg_len = len(text)
                    cased_seg = final_new[cursor:cursor + seg_len]
                    if tag == "normal" and cased_seg != text:
                        new_segments.append(("added", cased_seg))
                    else:
                        new_segments.append((tag, cased_seg))
                    cursor += seg_len
            else:
                new_segments.append(("added" if final_new != orig else "normal", final_new))

            row.NewName = final_new
            row.HasChange = (final_new != orig)
            row.Include = row.HasChange
            row.OriginalSegments = orig_segments
            row.NewSegments = new_segments
            display_list.Add(row)

        self.dataGrid.ItemsSource = display_list
        self._update_status_and_header()

    # ==========================================================
    # UI EVENT HANDLERS
    # ==========================================================
    def OnOriginalTextBlockUpdate(self, sender, args):
        row = sender.DataContext
        if isinstance(row, ElementRow):
            self._populate_textblock(sender, row.OriginalSegments, muted=not row.HasChange)

    def OnNewTextBlockUpdate(self, sender, args):
        row = sender.DataContext
        if isinstance(row, ElementRow):
            self._populate_textblock(sender, row.NewSegments, muted=not row.HasChange)

    def OnSelectAllLoaded(self, sender, args):
        self._select_all_cb = sender
        self._update_status_and_header()

    def SelectAllClicked(self, sender, args):
        if self._is_updating_select_all:
            return
        items = self.dataGrid.ItemsSource
        if items is None:
            return
        target_state = bool(sender.IsChecked)
        for row in items:
            row.Include = target_state
        self._update_status_and_header()

    def RowCheckboxClicked(self, sender, args):
        self._update_status_and_header()

    def OnDataGridRightClick(self, sender, args):
        dep = args.OriginalSource
        while dep is not None and not isinstance(dep, DataGridRow):
            if isinstance(dep, Visual):
                dep = VisualTreeHelper.GetParent(dep)
            else:
                dep = LogicalTreeHelper.GetParent(dep)
        if isinstance(dep, DataGridRow) and not dep.IsSelected:
            self.dataGrid.SelectedItems.Clear()
            dep.IsSelected = True
            dep.Focus()

    def _get_target_rows(self, sender):
        selected = [r for r in self.dataGrid.SelectedItems if isinstance(r, ElementRow)]
        if selected:
            return selected
        ctx = getattr(sender, "DataContext", None)
        if isinstance(ctx, ElementRow):
            return [ctx]
        return []

    def CategoryChanged(self, sender, args):
        if self._is_initializing:
            return
        if sender.IsChecked:
            self.current_category = to_text(sender.Content)
            self._update_scope_control_state()
            self._raise_action("refresh")

    def ScopeChanged(self, sender, args):
        if self._is_initializing:
            return
        item = self.cmbScope.SelectedItem
        if item is not None:
            self.current_scope = to_text(item.Content)
            self._raise_action("refresh")

    def InputChanged(self, sender, args):
        if self._is_initializing:
            return
        if hasattr(self, "debounce_timer"):
            self.debounce_timer.Stop()
            self.debounce_timer.Start()

    def on_debounce_tick(self, sender, args):
        self.debounce_timer.Stop()
        self.update_preview()

    def RefreshData(self, sender, args):
        self._raise_action("refresh")

    def ClearInputs(self, sender, args):
        self._is_initializing = True
        try:
            self.txtFind.Text = u""
            self.txtReplace.Text = u""
            self.txtPrefix.Text = u""
            self.txtSuffix.Text = u""
            self.chkRegex.IsChecked = False
            self.cmbCaseMode.SelectedIndex = 0
        finally:
            self._is_initializing = False
        if self._last_banner_was_regex_error:
            self.hide_banner()
        self.update_preview()

    def ToggleBannerDetails(self, sender, args):
        self._banner_details_expanded = not self._banner_details_expanded
        if self._banner_details_expanded:
            self.bannerDetailsScroll.Visibility = Visibility.Visible
            self.btnBannerDetails.Content = u"Details \u25B4"
        else:
            self.bannerDetailsScroll.Visibility = Visibility.Collapsed
            self.btnBannerDetails.Content = u"Details \u25BE"

    def CloseBanner(self, sender, args):
        self.hide_banner()

    def SelectElement(self, sender, args):
        rows = self._get_target_rows(sender)
        if rows:
            self._raise_action("select", [r.ElementId for r in rows])

    def ShowElement(self, sender, args):
        rows = self._get_target_rows(sender)
        if rows:
            self._raise_action("show", [r.ElementId for r in rows])

    def IncludeSelectedRows(self, sender, args):
        for row in self._get_target_rows(sender):
            row.Include = True
        self._update_status_and_header()

    def ExcludeSelectedRows(self, sender, args):
        for row in self._get_target_rows(sender):
            row.Include = False
        self._update_status_and_header()

    def ApplyChanges(self, sender, args):
        if hasattr(self, "debounce_timer") and self.debounce_timer.IsEnabled:
            self.debounce_timer.Stop()
            self.update_preview()

        items = self.dataGrid.ItemsSource
        rows_to_process = [row for row in items if row.Include] if items is not None else []

        if not rows_to_process:
            self.show_banner("warning", u"No elements are checked to apply.")
            return

        self.btnApply.IsEnabled = False
        self._raise_action("apply", rows_to_process)

    def OnWindowKeyDown(self, sender, args):
        if args.Key == Key.Escape:
            self.Close()
            args.Handled = True
        elif args.Key == Key.F5:
            self._raise_action("refresh")
            args.Handled = True
        elif args.Key == Key.F and (Keyboard.Modifiers & ModifierKeys.Control) == ModifierKeys.Control:
            self.txtFind.Focus()
            self.txtFind.SelectAll()
            args.Handled = True

    def OnWindowClosed(self, sender, args):
        try:
            if hasattr(self, "debounce_timer") and self.debounce_timer is not None:
                self.debounce_timer.Stop()
        except Exception:
            pass
        try:
            if hasattr(self, "ext_event") and self.ext_event is not None:
                self.ext_event.Dispose()
        except Exception:
            pass
        try:
            app = Application.Current
            if app is not None and app.Properties.Contains(_WINDOW_PROP_KEY):
                app.Properties.Remove(_WINDOW_PROP_KEY)
        except Exception:
            pass


def launch_window():
    try:
        app = Application.Current
        if app is not None and app.Properties.Contains(_WINDOW_PROP_KEY):
            existing = app.Properties[_WINDOW_PROP_KEY]
            if existing is not None and existing.IsLoaded:
                existing.Activate()
                return existing
            app.Properties.Remove(_WINDOW_PROP_KEY)
    except Exception:
        pass

    win = FindReplaceWindow("ui.xaml")
    try:
        app = Application.Current
        if app is not None:
            app.Properties[_WINDOW_PROP_KEY] = win
    except Exception:
        pass
    win.Show()
    return win


__window__ = launch_window()
