// ============================================================================
// NXProxyHost.cs — Non-blocking .NET in-process HTTP bridge for Siemens NX
//
// Runs inside ugraf.exe's CLR with ZERO Python background threads and ZERO
// "Work in Progress" dialog. Listens on localhost via HttpListener on a CLR
// thread, marshals each request onto NX's main UI thread via WinForms
// Control.BeginInvoke, and invokes nx_proxy/bridge/nx_entrypoint.py through
// NXOpen.Session.Execute() so NX cleanly manages Python's GIL and main-thread
// execution while the user keeps 100% interactive control of NX.
// ============================================================================

using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Net;
using System.Reflection;
using System.Text;
using System.Threading;
using System.Windows.Forms;
using NXOpen;

public class NXProxyHost
{
    private static readonly object StateLock = new object();
    private static HttpListener _listener;
    private static Thread _acceptThread;
    private static Control _uiInvoker;
    private static Session _session;
    private static volatile bool _running;

    private static string _host = "127.0.0.1";
    private static int _port = 8765;
    private static string _token = null;
    private static string _pyEntrypoint = null;
    private static string _stateFile = null;

    // ------------------------------------------------------------------------
    // NX Entrypoints
    // ------------------------------------------------------------------------

    public static int Startup()
    {
        string autoStart = Environment.GetEnvironmentVariable("NX_PROXY_AUTO_START");
        if (!string.IsNullOrEmpty(autoStart))
        {
            string norm = autoStart.Trim().ToLowerInvariant();
            if (norm == "0" || norm == "false" || norm == "no" || norm == "off")
            {
                return 0;
            }
        }
        return StartHost(showListingMessage: false);
    }

    public static int Main(string[] args)
    {
        if (args != null && args.Length > 0)
        {
            string cmd = (args[0] ?? "").Trim().ToLowerInvariant();
            if (cmd == "stop")
            {
                StopHost();
                ShowStatusMessage("nx-proxy host stopped.");
                return 0;
            }
            if (cmd == "status")
            {
                ShowStatusMessage(_running
                    ? string.Format("nx-proxy host RUNNING on http://{0}:{1} (mode=dotnet_winforms_invoke)", _host, _port)
                    : "nx-proxy host is NOT running.");
                return 0;
            }
        }
        return StartHost(showListingMessage: true);
    }

    public static int GetUnloadOption(string arg)
    {
        return (int)Session.LibraryUnloadOption.Explicitly;
    }

    public static void UnloadLibrary(string arg)
    {
        StopHost();
    }

    // ------------------------------------------------------------------------
    // Lifecycle
    // ------------------------------------------------------------------------

    private static int StartHost(bool showListingMessage)
    {
        lock (StateLock)
        {
            if (_running)
            {
                if (showListingMessage)
                {
                    ShowStatusMessage(string.Format("nx-proxy host already running on http://{0}:{1}", _host, _port));
                }
                return 0;
            }

            try
            {
                _session = Session.GetSession();
                ResolveConfig();

                if (string.IsNullOrEmpty(_pyEntrypoint) || !File.Exists(_pyEntrypoint))
                {
                    Log("ERROR: Could not locate nx_entrypoint.py (tried: " + (_pyEntrypoint ?? "<null>") + ")");
                    return 1;
                }

                // Create a lightweight hidden WinForms Control on NX's main UI thread.
                // Reading .Handle forces HWND creation on this thread so BeginInvoke
                // marshals callbacks onto NX's Win32 message loop cleanly.
                _uiInvoker = new Control();
                IntPtr handle = _uiInvoker.Handle;
                if (handle == IntPtr.Zero)
                {
                    Log("ERROR: Failed to allocate WinForms dispatcher handle on NX main thread.");
                    return 1;
                }

                _listener = new HttpListener();
                string prefix = string.Format("http://{0}:{1}/", _host, _port);
                _listener.Prefixes.Add(prefix);
                _listener.Start();

                _running = true;
                _acceptThread = new Thread(AcceptLoop);
                _acceptThread.IsBackground = true;
                _acceptThread.Name = "NXProxyHost-Http";
                _acceptThread.Start();

                WriteSessionState();
                string msg = string.Format("nx-proxy host listening on http://{0}:{1} (mode=dotnet_winforms_invoke)", _host, _port);
                Log(msg);
                if (showListingMessage)
                {
                    ShowStatusMessage(msg);
                }
                return 0;
            }
            catch (Exception ex)
            {
                Log("ERROR starting nx-proxy host: " + ex);
                StopHostInternal();
                if (showListingMessage)
                {
                    ShowStatusMessage("nx-proxy host failed to start: " + ex.Message);
                }
                return 1;
            }
        }
    }

    private static void StopHost()
    {
        lock (StateLock)
        {
            StopHostInternal();
        }
    }

    private static void StopHostInternal()
    {
        _running = false;
        if (_listener != null)
        {
            try { _listener.Stop(); } catch { }
            try { _listener.Close(); } catch { }
            _listener = null;
        }
        if (_uiInvoker != null)
        {
            Control inv = _uiInvoker;
            _uiInvoker = null;
            try
            {
                if (!inv.IsDisposed)
                {
                    if (inv.InvokeRequired)
                    {
                        inv.BeginInvoke((Action)(() => { try { inv.Dispose(); } catch { } }));
                    }
                    else
                    {
                        inv.Dispose();
                    }
                }
            }
            catch { }
        }
        RemoveSessionState();
        Log("nx-proxy host stopped.");
    }

    // ------------------------------------------------------------------------
    // HTTP Accept & Request Dispatch
    // ------------------------------------------------------------------------

    private static void AcceptLoop()
    {
        while (_running)
        {
            HttpListenerContext ctx = null;
            try
            {
                HttpListener l = _listener;
                if (l == null || !l.IsListening) break;
                ctx = l.GetContext();
            }
            catch (HttpListenerException)
            {
                break;
            }
            catch (ObjectDisposedException)
            {
                break;
            }
            catch (Exception ex)
            {
                Log("AcceptLoop error: " + ex.Message);
                if (!_running) break;
                Thread.Sleep(50);
                continue;
            }

            if (ctx != null)
            {
                HttpListenerContext localCtx = ctx;
                ThreadPool.QueueUserWorkItem(_ => HandleContext(localCtx));
            }
        }
    }

    private static void HandleContext(HttpListenerContext ctx)
    {
        try
        {
            HttpListenerRequest req = ctx.Request;

            // Optional bearer/header token check
            if (!string.IsNullOrEmpty(_token))
            {
                string auth = req.Headers["Authorization"] ?? "";
                string supplied = "";
                if (auth.StartsWith("Bearer ", StringComparison.Ordinal))
                {
                    supplied = auth.Substring(7).Trim();
                }
                else if (!string.IsNullOrEmpty(req.Headers["X-NX-Proxy-Token"]))
                {
                    supplied = req.Headers["X-NX-Proxy-Token"].Trim();
                }
                if (!ConstantTimeEquals(supplied, _token))
                {
                    WriteJsonResponse(ctx.Response, 401,
                        "{\"ok\":false,\"error_code\":\"UNAUTHORIZED\",\"error\":\"Missing or invalid NX_PROXY_TOKEN.\"}");
                    return;
                }
            }

            string path = (req.Url != null ? req.Url.AbsolutePath : "/").TrimEnd('/');
            if (string.IsNullOrEmpty(path)) path = "/";

            if (req.HttpMethod == "POST" && path == "/shutdown")
            {
                WriteJsonResponse(ctx.Response, 200,
                    "{\"ok\":true,\"message\":\"NX proxy host shutting down.\"}");
                ThreadPool.QueueUserWorkItem(_ => StopHost());
                return;
            }

            string bodyRaw = "";
            if (req.HasEntityBody)
            {
                using (var reader = new StreamReader(req.InputStream, Encoding.UTF8))
                {
                    bodyRaw = reader.ReadToEnd();
                }
            }

            double timeoutSec = ExtractTimeoutSeconds(req, bodyRaw, 60.0);
            string envelopeJson = BuildRequestEnvelopeJson(req, path, bodyRaw);

            string pyResultJson = InvokeOnNXMainThread(envelopeJson, timeoutSec);
            if (pyResultJson == null)
            {
                WriteJsonResponse(ctx.Response, 504,
                    "{\"ok\":false,\"error_code\":\"DISPATCH_TIMEOUT\",\"error\":\"Timed out waiting for NX main thread.\"}");
                return;
            }

            int statusCode;
            string responseBody;
            UnwrapPythonResponse(pyResultJson, out statusCode, out responseBody);
            WriteJsonResponse(ctx.Response, statusCode, responseBody);
        }
        catch (Exception ex)
        {
            try
            {
                string err = "{\"ok\":false,\"error_code\":\"HOST_ERROR\",\"error\":" + JsonEscape(ex.Message) + "}";
                WriteJsonResponse(ctx.Response, 500, err);
            }
            catch { }
        }
    }

    private static string InvokeOnNXMainThread(string requestEnvelopeJson, double timeoutSec)
    {
        Control invoker = _uiInvoker;
        if (invoker == null || invoker.IsDisposed || !invoker.IsHandleCreated)
        {
            throw new InvalidOperationException("NX main-thread dispatcher is not initialized.");
        }

        string result = null;
        Exception capturedEx = null;
        using (var done = new ManualResetEventSlim(false))
        {
            invoker.BeginInvoke((Action)(() =>
            {
                try
                {
                    Session sess = _session ?? Session.GetSession();
                    object ret = sess.Execute(
                        _pyEntrypoint,
                        null,
                        "handle_http_request",
                        new object[] { requestEnvelopeJson }
                    );
                    result = ret != null ? ret.ToString() : "{\"status\":500,\"body\":{\"ok\":false,\"error\":\"Empty response from nx_entrypoint.py\"}}";
                }
                catch (Exception ex)
                {
                    capturedEx = ex;
                }
                finally
                {
                    done.Set();
                }
            }));

            int waitMs = (int)Math.Max(1000, Math.Min(int.MaxValue - 1, timeoutSec * 1000.0));
            if (!done.Wait(waitMs))
            {
                return null;
            }
        }

        if (capturedEx != null)
        {
            throw capturedEx;
        }
        return result;
    }

    // ------------------------------------------------------------------------
    // Configuration & Discovery State
    // ------------------------------------------------------------------------

    private static void ResolveConfig()
    {
        string envHost = Environment.GetEnvironmentVariable("NX_PROXY_HOST");
        _host = !string.IsNullOrEmpty(envHost) ? envHost.Trim() : "127.0.0.1";

        string envPort = Environment.GetEnvironmentVariable("NX_PROXY_PORT");
        int parsedPort;
        _port = (!string.IsNullOrEmpty(envPort) && int.TryParse(envPort, out parsedPort)) ? parsedPort : 8765;

        string envToken = Environment.GetEnvironmentVariable("NX_PROXY_TOKEN");
        _token = string.IsNullOrEmpty(envToken) ? null : envToken;

        string envState = Environment.GetEnvironmentVariable("NX_PROXY_STATE_FILE");
        if (!string.IsNullOrEmpty(envState))
        {
            _stateFile = envState;
        }
        else
        {
            string localApp = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
            if (string.IsNullOrEmpty(localApp)) localApp = Path.GetTempPath();
            _stateFile = Path.Combine(Path.Combine(localApp, "nx-proxy"), "session.json");
        }

        string repoOverride = Environment.GetEnvironmentVariable("NX_PROXY_REPO_ROOT");
        if (!string.IsNullOrEmpty(repoOverride))
        {
            _pyEntrypoint = Path.Combine(repoOverride, "nx_proxy", "bridge", "nx_entrypoint.py");
            return;
        }

        // Walk upward from NXProxyHost.dll looking for nx_proxy\bridge\nx_entrypoint.py
        string asmDir = Path.GetDirectoryName(typeof(NXProxyHost).Assembly.Location) ?? "";
        DirectoryInfo dir = string.IsNullOrEmpty(asmDir) ? null : new DirectoryInfo(asmDir);
        for (int i = 0; i < 6 && dir != null; i++)
        {
            string candidate = Path.Combine(dir.FullName, "nx_proxy", "bridge", "nx_entrypoint.py");
            if (File.Exists(candidate))
            {
                _pyEntrypoint = candidate;
                return;
            }
            dir = dir.Parent;
        }
    }

    private static void WriteSessionState()
    {
        if (string.IsNullOrEmpty(_stateFile)) return;
        try
        {
            string dir = Path.GetDirectoryName(_stateFile);
            if (!string.IsNullOrEmpty(dir)) Directory.CreateDirectory(dir);

            string nxVer = "";
            try { nxVer = _session.GetEnvironmentVariableValue("NX_FULL_VERSION") ?? ""; } catch { }
            bool isBatch = false;
            try { isBatch = _session.IsBatch; } catch { }

            double epoch = (DateTime.UtcNow - new DateTime(1970, 1, 1, 0, 0, 0, DateTimeKind.Utc)).TotalSeconds;
            string json = "{\n"
                + "  \"host\": " + JsonEscape(_host) + ",\n"
                + "  \"port\": " + _port + ",\n"
                + "  \"pid\": " + Process.GetCurrentProcess().Id + ",\n"
                + "  \"dispatch_mode\": \"dotnet_winforms_invoke\",\n"
                + "  \"token_required\": " + (!string.IsNullOrEmpty(_token) ? "true" : "false") + ",\n"
                + "  \"nx_version\": " + JsonEscape(nxVer) + ",\n"
                + "  \"is_batch\": " + (isBatch ? "true" : "false") + ",\n"
                + "  \"started_at\": " + epoch.ToString(System.Globalization.CultureInfo.InvariantCulture) + "\n"
                + "}\n";

            string tmp = _stateFile + ".tmp";
            File.WriteAllText(tmp, json, new UTF8Encoding(false));
            if (File.Exists(_stateFile)) File.Delete(_stateFile);
            File.Move(tmp, _stateFile);
        }
        catch { }
    }

    private static void RemoveSessionState()
    {
        if (string.IsNullOrEmpty(_stateFile)) return;
        try
        {
            if (File.Exists(_stateFile)) File.Delete(_stateFile);
        }
        catch { }
    }

    // ------------------------------------------------------------------------
    // Helpers (zero external JSON dependencies)
    // ------------------------------------------------------------------------

    private static string BuildRequestEnvelopeJson(HttpListenerRequest req, string path, string bodyRaw)
    {
        var sb = new StringBuilder(256 + bodyRaw.Length);
        sb.Append("{");
        sb.Append("\"method\":").Append(JsonEscape(req.HttpMethod)).Append(",");
        sb.Append("\"path\":").Append(JsonEscape(path)).Append(",");
        sb.Append("\"host\":").Append(JsonEscape(_host)).Append(",");
        sb.Append("\"port\":").Append(_port).Append(",");
        sb.Append("\"dispatch_mode\":\"dotnet_winforms_invoke\",");
        sb.Append("\"query\":{");
        bool first = true;
        foreach (string key in req.QueryString.AllKeys)
        {
            if (key == null) continue;
            if (!first) sb.Append(",");
            first = false;
            sb.Append(JsonEscape(key)).Append(":").Append(JsonEscape(req.QueryString[key] ?? ""));
        }
        sb.Append("},");
        sb.Append("\"body_raw\":").Append(JsonEscape(bodyRaw));
        sb.Append("}");
        return sb.ToString();
    }

    private static void UnwrapPythonResponse(string envelope, out int statusCode, out string bodyJson)
    {
        // Expected format from nx_entrypoint.py: {"status": 200, "body": {...}}
        statusCode = 200;
        bodyJson = envelope;
        if (string.IsNullOrEmpty(envelope)) return;

        int statusIdx = envelope.IndexOf("\"status\"", StringComparison.Ordinal);
        int bodyIdx = envelope.IndexOf("\"body\"", StringComparison.Ordinal);
        if (statusIdx >= 0 && bodyIdx > statusIdx)
        {
            int colon1 = envelope.IndexOf(':', statusIdx + 8);
            int comma = envelope.IndexOf(',', colon1 + 1);
            if (colon1 > 0 && comma > colon1)
            {
                int parsed;
                if (int.TryParse(envelope.Substring(colon1 + 1, comma - colon1 - 1).Trim(), out parsed))
                {
                    statusCode = parsed;
                }
            }
            int colon2 = envelope.IndexOf(':', bodyIdx + 6);
            int endBrace = envelope.LastIndexOf('}');
            if (colon2 > 0 && endBrace > colon2)
            {
                bodyJson = envelope.Substring(colon2 + 1, endBrace - colon2 - 1).Trim();
            }
        }
    }

    private static double ExtractTimeoutSeconds(HttpListenerRequest req, string bodyRaw, double fallback)
    {
        string q = req.QueryString["timeout"];
        double val;
        if (!string.IsNullOrEmpty(q) && double.TryParse(q, System.Globalization.NumberStyles.Float, System.Globalization.CultureInfo.InvariantCulture, out val))
        {
            return Math.Max(1.0, val);
        }
        // Lightweight scan for "timeout": <number> in JSON body
        if (!string.IsNullOrEmpty(bodyRaw))
        {
            int idx = bodyRaw.IndexOf("\"timeout\"", StringComparison.Ordinal);
            if (idx >= 0)
            {
                int colon = bodyRaw.IndexOf(':', idx + 9);
                if (colon > 0)
                {
                    int start = colon + 1;
                    while (start < bodyRaw.Length && char.IsWhiteSpace(bodyRaw[start])) start++;
                    int end = start;
                    while (end < bodyRaw.Length && (char.IsDigit(bodyRaw[end]) || bodyRaw[end] == '.')) end++;
                    if (end > start && double.TryParse(bodyRaw.Substring(start, end - start), System.Globalization.NumberStyles.Float, System.Globalization.CultureInfo.InvariantCulture, out val))
                    {
                        return Math.Max(1.0, val);
                    }
                }
            }
        }
        return fallback;
    }

    private static void WriteJsonResponse(HttpListenerResponse resp, int statusCode, string jsonBody)
    {
        byte[] bytes = Encoding.UTF8.GetBytes(jsonBody ?? "{}");
        resp.StatusCode = statusCode;
        resp.ContentType = "application/json; charset=utf-8";
        resp.ContentLength64 = bytes.Length;
        resp.KeepAlive = false;
        using (Stream s = resp.OutputStream)
        {
            s.Write(bytes, 0, bytes.Length);
        }
    }

    private static string JsonEscape(string s)
    {
        if (s == null) return "null";
        var sb = new StringBuilder(s.Length + 2);
        sb.Append('"');
        foreach (char c in s)
        {
            switch (c)
            {
                case '"': sb.Append("\\\""); break;
                case '\\': sb.Append("\\\\"); break;
                case '\b': sb.Append("\\b"); break;
                case '\f': sb.Append("\\f"); break;
                case '\n': sb.Append("\\n"); break;
                case '\r': sb.Append("\\r"); break;
                case '\t': sb.Append("\\t"); break;
                default:
                    if (c < 0x20)
                    {
                        sb.AppendFormat("\\u{0:x4}", (int)c);
                    }
                    else
                    {
                        sb.Append(c);
                    }
                    break;
            }
        }
        sb.Append('"');
        return sb.ToString();
    }

    private static bool ConstantTimeEquals(string a, string b)
    {
        if (a == null || b == null || a.Length != b.Length) return false;
        int diff = 0;
        for (int i = 0; i < a.Length; i++) diff |= a[i] ^ b[i];
        return diff == 0;
    }

    private static void Log(string msg)
    {
        try
        {
            Session s = _session ?? Session.GetSession();
            if (s != null) s.LogFile.WriteLine("[nx-proxy] " + msg);
        }
        catch { }
    }

    private static void ShowStatusMessage(string msg)
    {
        try
        {
            Session s = _session ?? Session.GetSession();
            if (s != null && !s.IsBatch)
            {
                ListingWindow lw = s.ListingWindow;
                lw.Open();
                lw.WriteLine(msg);
            }
        }
        catch { }
    }
}
