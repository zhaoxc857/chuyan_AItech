// Compiled locally with the Windows .NET Framework compiler. No third-party packages.
using System;
using System.Collections;
using System.Collections.Generic;
using System.Diagnostics;
using System.Linq;
using System.Runtime.InteropServices;
using System.Text;
using System.Web.Script.Serialization;
using System.Windows.Automation;

class DesktopBridge {
    static JavaScriptSerializer Json = new JavaScriptSerializer { MaxJsonLength = 16777216 };
    [DllImport("user32.dll")] static extern bool ShowWindow(IntPtr h, int command);
    [DllImport("user32.dll")] static extern bool SetForegroundWindow(IntPtr h);
    static AutomationElement SelectWindow(Dictionary<string, object> request) {
        long desired = request.ContainsKey("hwnd") ? Convert.ToInt64(request["hwnd"]) : 0;
        if (desired != 0) {
            var selected = AutomationElement.FromHandle(new IntPtr(desired));
            if (Process.GetProcessById(selected.Current.ProcessId).ProcessName.ToLowerInvariant() != "claude")
                throw new Exception("Refusing to operate a window outside Claude Desktop.");
            if (selected.Current.Name == "Claude") ShowWindow(new IntPtr(desired), 9);
            return selected;
        }
        var candidates = new List<AutomationElement>();
        foreach (var process in Process.GetProcessesByName("claude")) {
            try {
                var handle = process.MainWindowHandle;
                if (handle == IntPtr.Zero) continue;
                var window = AutomationElement.FromHandle(handle);
                if (window.Current.Name != "Claude") continue;
                candidates.Add(window);
            } catch { }
        }
        if (candidates.Count != 1) throw new Exception("Expected one Claude Desktop window; found " + candidates.Count);
        var root = candidates[0];
        try { ((WindowPattern)root.GetCurrentPattern(WindowPattern.Pattern)).SetWindowVisualState(WindowVisualState.Normal); } catch { }
        ShowWindow(new IntPtr(root.Current.NativeWindowHandle), 9);
        return root;
    }
    static string StringValue(AutomationElement node, AutomationProperty property, bool cached) {
        try {
            object value = cached ? node.GetCachedPropertyValue(property, true) : node.GetCurrentPropertyValue(property, true);
            return value == AutomationElement.NotSupported || value == null ? "" : Convert.ToString(value);
        } catch { return ""; }
    }
    static void Walk(AutomationElement node, int parent, int depth, List<object> rows) {
        if (depth > 70 || rows.Count >= 6000) return;
        int index = rows.Count;
        try {
            string type = node.Cached.ControlType.ProgrammaticName.Replace("ControlType.", "");
            string value = StringValue(node, ValuePattern.ValueProperty, true);
            if (value == "" && type == "Document") value = StringValue(node, AutomationProperty.LookupById(30093), true);
            var bounds = node.Cached.BoundingRectangle;
            rows.Add(new { index=index, parent=parent, depth=depth, name=node.Cached.Name,
                type=type, automation_id=node.Cached.AutomationId, value=value,
                enabled=node.Cached.IsEnabled, offscreen=node.Cached.IsOffscreen,
                runtime_id=node.GetRuntimeId(), bounds=bounds.IsEmpty ? new double[]{0,0,0,0} :
                    new double[]{bounds.X,bounds.Y,bounds.Width,bounds.Height} });
            foreach (AutomationElement child in node.CachedChildren) Walk(child, index, depth+1, rows);
        } catch { }
    }
    static object Snapshot(AutomationElement root) {
        var cache = new CacheRequest();
        cache.TreeScope = TreeScope.Subtree;
        foreach (var property in new[]{AutomationElement.NameProperty, AutomationElement.ControlTypeProperty,
                AutomationElement.AutomationIdProperty, AutomationElement.IsEnabledProperty,
                AutomationElement.IsOffscreenProperty, AutomationElement.BoundingRectangleProperty,
                ValuePattern.ValueProperty, AutomationProperty.LookupById(30093)}) if (property != null) cache.Add(property);
        var rows = new List<object>();
        Walk(root.GetUpdatedCache(cache), -1, 0, rows);
        return new { hwnd=(long)root.Current.NativeWindowHandle, nodes=rows };
    }
    static AutomationElement Target(AutomationElement root, Dictionary<string, object> request) {
        var numbers = ((IEnumerable)request["runtime_id"]).Cast<object>().Select(Convert.ToInt32).ToArray();
        if (root.GetRuntimeId().SequenceEqual(numbers)) return root;
        foreach (AutomationElement node in root.FindAll(TreeScope.Descendants, Condition.TrueCondition)) {
            try { if (node.GetRuntimeId().SequenceEqual(numbers)) return node; } catch { }
        }
        throw new Exception("Element changed or disappeared; take a fresh snapshot before retrying.");
    }
    static void Invoke(AutomationElement node) {
        object pattern;
        if (node.TryGetCurrentPattern(InvokePattern.Pattern, out pattern)) { ((InvokePattern)pattern).Invoke(); return; }
        if (node.TryGetCurrentPattern(ExpandCollapsePattern.Pattern, out pattern)) {
            ((ExpandCollapsePattern)pattern).Expand(); return;
        }
        // Some Electron buttons expose their default action through LegacyIAccessible.
        foreach (var available in node.GetSupportedPatterns()) {
            if (!available.ProgrammaticName.Contains("LegacyIAccessible")) continue;
            var legacy = node.GetCurrentPattern(available);
            var action = legacy.GetType().GetMethod("DoDefaultAction");
            if (action != null) { action.Invoke(legacy, new object[0]); return; }
        }
        throw new Exception("Button exposes no supported Invoke/default action; no blind coordinate click was sent.");
    }
    [STAThread] static int Main(string[] args) {
        Console.InputEncoding = new UTF8Encoding(false);
        Console.OutputEncoding = new UTF8Encoding(false);
        try {
            if (args.Length == 1 && args[0] == "--self-test") {
                Console.WriteLine(Json.Serialize(new { ok=true, value="UIAutomation assemblies loaded; no UI interaction",
                    legacyValueProperty=AutomationProperty.LookupById(30093) != null })); return 0;
            }
            var request = Json.Deserialize<Dictionary<string, object>>(Console.In.ReadToEnd());
            string actionName = Convert.ToString(request["action"]);
            var root = SelectWindow(request);
            if (actionName == "snapshot") Console.WriteLine(Json.Serialize(new {ok=true,value=Snapshot(root)}));
            else if (actionName == "dialogs") {
                var found = new List<object>();
                foreach (AutomationElement w in AutomationElement.RootElement.FindAll(TreeScope.Children,
                        new PropertyCondition(AutomationElement.ProcessIdProperty, root.Current.ProcessId))) {
                    if (w.Current.NativeWindowHandle != root.Current.NativeWindowHandle) found.Add(Snapshot(w));
                }
                Console.WriteLine(Json.Serialize(new {ok=true,value=found}));
            } else {
                SetForegroundWindow(new IntPtr(root.Current.NativeWindowHandle));
                var target = Target(root, request);
                if (actionName == "invoke") Invoke(target);
                else if (actionName == "set_value") {
                    ((ValuePattern)target.GetCurrentPattern(ValuePattern.Pattern)).SetValue(Convert.ToString(request["value"]));
                } else if (actionName == "focus") target.SetFocus();
                else throw new Exception("Unsupported action");
                Console.WriteLine(Json.Serialize(new {ok=true,value="done"}));
            }
            return 0;
        } catch (Exception error) {
            Console.WriteLine(Json.Serialize(new {ok=false,error=error.GetBaseException().Message})); return 1;
        }
    }
}
