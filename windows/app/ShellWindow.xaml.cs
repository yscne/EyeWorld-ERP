using System;
using System.Collections.Generic;
using System.Collections.ObjectModel;
using System.ComponentModel;
using System.Diagnostics;
using System.Linq;
using System.Runtime.InteropServices;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using Microsoft.Web.WebView2.Core;

namespace SilvanEyeWorld
{
    /// <summary>A window with tabs. All its tabs share one sign-in; each window has its own.</summary>
    public partial class ShellWindow : Window
    {
        const string AppName = "Silvan Eye World";
        const string ShopCookie = "of_shop";
        static readonly HashSet<string> MenuItems = new HashSet<string>
        {
            "back", "forward", "reload", "print", "cut", "copy", "paste", "pasteAndMatchStyle",
            "undo", "redo", "selectAll", "copyImage", "saveImageAs",
        };

        readonly ObservableCollection<BrowserTab> _tabs = new ObservableCollection<BrowserTab>();
        readonly string _shop;
        Task _waiting;
        bool _asking, _closed;

        public int Number { get; }
        public bool CloseWithoutAsking { get; set; }

        BrowserTab Selected => TabList.SelectedItem as BrowserTab;

        public ShellWindow(int number, string shop)
        {
            Number = number;
            _shop = shop;
            InitializeComponent();
            if (number == 0) WindowState = WindowState.Maximized;
            TabList.ItemsSource = _tabs;
            ShowTitle();
            Loaded += (s, e) => _ = OpenTab(Server.Home.AbsoluteUri);
            PreviewKeyDown += Shortcuts;
        }

        // --------------------------------------------------------------- tabs
        async Task OpenTab(string address)
        {
            await ServerAnswers();
            if (_closed) return;
            BrowserTab tab = await AddTab();
            if (tab != null) tab.Core.Navigate(address);
        }

        /// <summary>A new empty tab, ready to go to a page. Null when it could not be made or was closed meanwhile.</summary>
        async Task<BrowserTab> AddTab()
        {
            var tab = new BrowserTab();
            bool first = _tabs.Count == 0;
            Pages.Children.Add(tab.View);
            _tabs.Add(tab);
            FitTabs();
            TabList.SelectedItem = tab;
            try
            {
                CoreWebView2Environment env = await App.Current.Environment;
                CoreWebView2ControllerOptions options = env.CreateCoreWebView2ControllerOptions();
                options.ProfileName = Number == 0 ? "main" : "window-" + Number;
                await tab.View.EnsureCoreWebView2Async(env, options);
                if (!_tabs.Contains(tab)) return null;
                await SetUp(tab);
                if (first && Number > 0) await StartSignedOut(tab.Core);
                return _tabs.Contains(tab) ? tab : null;
            }
            catch (WebView2RuntimeNotFoundException)
            {
                MessageBox.Show(this, "A part of Windows this app needs (Microsoft Edge WebView2) is missing. " +
                                      "Run the Silvan Eye World setup again.", AppName);
            }
            catch (Exception e) when (e is COMException || e is InvalidOperationException || e is ObjectDisposedException)
            {
                if (_tabs.Contains(tab) && !_closed)
                    MessageBox.Show(this, "The tab could not be opened: " + e.Message, AppName);
            }
            Remove(tab);
            return null;
        }

        async Task SetUp(BrowserTab tab)
        {
            CoreWebView2 core = tab.Core;
            core.Settings.AreDevToolsEnabled = false;
            core.Settings.AreHostObjectsAllowed = false;
            core.Settings.IsWebMessageEnabled = true;       // only for the label printer
            core.Settings.IsStatusBarEnabled = false;
            core.DocumentTitleChanged += (s, e) =>
            {
                if (!string.IsNullOrWhiteSpace(core.DocumentTitle)) tab.Title = core.DocumentTitle;
                if (tab == Selected) ShowTitle();
            };
            core.HistoryChanged += (s, e) => { if (tab == Selected) BackButton.IsEnabled = core.CanGoBack; };
            core.NavigationStarting += (s, e) => Leaving(tab, e);
            core.NavigationCompleted += (s, e) => Arrived(tab, e);
            core.NewWindowRequested += (s, e) => AsksForWindow(e);
            core.WindowCloseRequested += (s, e) => _ = CloseTab(tab);
            core.ContextMenuRequested += (s, e) => RightClick(tab, e);
            core.WebMessageReceived += (s, e) => PageAsks(core, e);
            core.ProcessFailed += (s, e) =>
            {
                if (e.ProcessFailedKind == CoreWebView2ProcessFailedKind.BrowserProcessExited) App.Current.StartAgain();
                else if (e.ProcessFailedKind == CoreWebView2ProcessFailedKind.RenderProcessExited) core.Reload();
            };
            await core.AddScriptToExecuteOnDocumentCreatedAsync(PageScripts.OnOpen);
        }

        void Remove(BrowserTab tab)
        {
            int at = _tabs.IndexOf(tab);
            if (at < 0) return;
            bool selected = tab == Selected;
            _tabs.RemoveAt(at);
            Pages.Children.Remove(tab.View);
            tab.View.Dispose();
            FitTabs();
            if (_tabs.Count == 0) Close();
            else if (selected) TabList.SelectedItem = _tabs[Math.Min(at, _tabs.Count - 1)];
        }

        async Task CloseTab(BrowserTab tab)
        {
            if (_tabs.Count == 1) Close();          // asks about unsaved work itself
            else if (await MayClose(tab)) Remove(tab);
        }

        async Task<bool> MayClose(BrowserTab tab)
        {
            if (tab.Core == null) return true;
            try
            {
                Task<string> unsaved = tab.Core.ExecuteScriptAsync(PageScripts.HasUnsaved);
                // a page that no longer answers must still be closable
                if (await Task.WhenAny(unsaved, Task.Delay(2000)) != unsaved || await unsaved != "true") return true;
            }
            catch (Exception e) when (e is COMException || e is InvalidOperationException || e is ObjectDisposedException)
            {
                return true;
            }
            TabList.SelectedItem = tab;
            return MessageBox.Show(this, "This page has changes that are not saved. Close it anyway?", AppName,
                                   MessageBoxButton.YesNo, MessageBoxImage.Warning) == MessageBoxResult.Yes;
        }

        void FitTabs() =>
            TabList.Width = Math.Max(0, Math.Min(_tabs.Count * 210.0, Strip.ActualWidth - 44));

        void ShowTitle()
        {
            string page = Selected == null ? "" : Selected.Title + " – ";
            Title = page + AppName + (Number > 0 ? " (window " + (Number + 1) + ")" : "");
        }

        // ---------------------------------------------------------- sign-in
        /// <summary>Forget who was signed in here last time. Held till carts stay: they are not in the cookies.</summary>
        async Task StartSignedOut(CoreWebView2 core)
        {
            await core.Profile.ClearBrowsingDataAsync(CoreWebView2BrowsingDataKinds.Cookies);
            if (string.IsNullOrEmpty(_shop)) return;
            CoreWebView2Cookie shop = core.CookieManager.CreateCookie(ShopCookie, _shop, Server.Home.Host, "/");
            shop.Expires = DateTime.Now.AddYears(1);
            shop.SameSite = CoreWebView2CookieSameSiteKind.Lax;
            core.CookieManager.AddOrUpdateCookie(shop);
        }

        /// <summary>The shop this computer works in, so a new window starts in the same one.</summary>
        public async Task<string> ChosenShop()
        {
            CoreWebView2 core = Selected?.Core;
            if (core == null) return null;
            List<CoreWebView2Cookie> cookies = await core.CookieManager.GetCookiesAsync(Server.Home.AbsoluteUri);
            return cookies.FirstOrDefault(c => c.Name == ShopCookie)?.Value;
        }

        // ------------------------------------------------------- moving about
        void Leaving(BrowserTab tab, CoreWebView2NavigationStartingEventArgs e)
        {
            tab.Going = e.Uri;
            if (!Server.IsWeb(e.Uri) || Server.IsOurs(e.Uri)) return;
            e.Cancel = true;
            OpenOutside(e.Uri);
            if (tab.LastGood == null && _tabs.Count > 1) Dispatcher.InvokeAsync(() => Remove(tab));
        }

        async void Arrived(BrowserTab tab, CoreWebView2NavigationCompletedEventArgs e)
        {
            bool returning = tab.Returning;
            tab.Returning = false;
            // some pages only show after a button was pressed and cannot be opened by their address
            if (returning && e.HttpStatusCode == 405) { tab.Core.Navigate(Server.Home.AbsoluteUri); return; }
            if (e.IsSuccess) { tab.LastGood = tab.Core.Source; return; }
            // A download also ends here, so ask the server itself before deciding that it is down.
            if (!Server.IsHere(tab.Going) || await Server.IsUp()) return;
            await ServerAnswers();
            // Back to the last good page, not a repeat of what failed: that could save something twice.
            if (_closed || !_tabs.Contains(tab)) return;
            tab.Returning = true;
            tab.Core.Navigate(tab.LastGood ?? Server.Home.AbsoluteUri);
        }

        async void AsksForWindow(CoreWebView2NewWindowRequestedEventArgs e)
        {
            e.Handled = true;
            if (Server.IsWeb(e.Uri) && !Server.IsOurs(e.Uri))
            {
                if (e.IsUserInitiated) OpenOutside(e.Uri);
                return;
            }
            using (e.GetDeferral())
            {
                BrowserTab tab = await AddTab();
                if (tab != null) e.NewWindow = tab.Core;
            }
        }

        static void OpenOutside(string address)
        {
            if (!Server.IsWeb(address)) return;
            try { Process.Start(new ProcessStartInfo(address) { UseShellExecute = true }); }
            catch (Win32Exception) { /* no web browser set up */ }
        }

        // ----------------------------------------------------- label printer
        static async void PageAsks(CoreWebView2 core, CoreWebView2WebMessageReceivedEventArgs e)
        {
            if (!Server.IsOurs(e.Source)) return;
            string message = e.WebMessageAsJson;
            string answer = await Task.Run(() => LabelPrinter.Answer(message));
            try { core.PostWebMessageAsJson(answer); }
            catch (Exception x) when (x is COMException || x is InvalidOperationException || x is ObjectDisposedException)
            {
                /* the page was closed meanwhile */
            }
        }

        // ------------------------------------------------------- right-click
        async void RightClick(BrowserTab tab, CoreWebView2ContextMenuRequestedEventArgs e)
        {
            using (e.GetDeferral())
            {
                string to = e.ContextMenuTarget.HasLinkUri ? e.ContextMenuTarget.LinkUri : null;
                try
                {
                    if (to == null)
                        to = new JavaScriptSerializer().Deserialize<string>(await tab.Core.ExecuteScriptAsync(PageScripts.ButtonAddress));
                    Trim(e.MenuItems);
                    if (to == null || !Server.IsWeb(to) || StaysOnPage(to, tab.Core.Source)) return;
                    bool ours = Server.IsOurs(to);
                    CoreWebView2Environment env = tab.Core.Environment;
                    CoreWebView2ContextMenuItem open = env.CreateContextMenuItem(
                        ours ? "Open in new tab" : "Open in web browser", null, CoreWebView2ContextMenuItemKind.Command);
                    open.CustomItemSelected += (s, x) =>
                        Dispatcher.InvokeAsync(() => { if (ours) _ = OpenTab(to); else OpenOutside(to); });
                    if (e.MenuItems.Count > 0)
                        e.MenuItems.Insert(0, env.CreateContextMenuItem("", null, CoreWebView2ContextMenuItemKind.Separator));
                    e.MenuItems.Insert(0, open);
                }
                catch (Exception x) when (x is COMException || x is InvalidOperationException || x is ObjectDisposedException)
                {
                    /* the page went away while its menu was being made */
                }
            }
        }

        /// <summary>Leave what is useful here: no developer tools, web search, sharing or saving of pages.</summary>
        static void Trim(IList<CoreWebView2ContextMenuItem> items)
        {
            bool Line(int i) => items[i].Kind == CoreWebView2ContextMenuItemKind.Separator;
            for (int i = items.Count - 1; i >= 0; i--)
                if (!Line(i) && !MenuItems.Contains(items[i].Name) &&
                    items[i].Name.IndexOf("spell", StringComparison.OrdinalIgnoreCase) < 0) items.RemoveAt(i);
            for (int i = items.Count - 1; i >= 0; i--)
                if (Line(i) && (i == 0 || i == items.Count - 1 || Line(i - 1))) items.RemoveAt(i);
        }

        static bool StaysOnPage(string to, string here) =>
            to.Contains("#") && to.Split('#')[0] == (here ?? "").Split('#')[0];

        // ---------------------------------------------- waiting for the server
        Task ServerAnswers() => _waiting == null || _waiting.IsCompleted ? _waiting = WaitForServer() : _waiting;

        async Task WaitForServer()
        {
            if (await Server.IsUp()) { ShowWaiting(false); return; }
            WaitingTitle.Text = "Starting " + AppName + "…";
            WaitingText.Text = "";
            StartButton.Visibility = Visibility.Collapsed;
            ShowWaiting(true);
            Stopwatch since = Stopwatch.StartNew();
            while (!_closed && !await Server.IsUp())
            {
                if (since.Elapsed > TimeSpan.FromSeconds(60) && StartButton.Visibility != Visibility.Visible)
                {
                    WaitingTitle.Text = AppName + " is not answering";
                    WaitingText.Text = "It normally starts with Windows. Press Start it and agree when Windows asks. This window " +
                                       "carries on by itself once it runs.\n\nFor support, the log is in C:\\ProgramData\\SilvanEyeWorld\\logs.";
                    StartButton.Visibility = Visibility.Visible;
                }
                await Task.Delay(700);
            }
            ShowWaiting(false);
        }

        void ShowWaiting(bool waiting)
        {
            Waiting.Visibility = waiting ? Visibility.Visible : Visibility.Collapsed;
            Pages.Visibility = waiting ? Visibility.Hidden : Visibility.Visible;   // web pages cover anything drawn over them
        }

        void StartClick(object sender, RoutedEventArgs e)
        {
            try
            {
                Process.Start(new ProcessStartInfo("schtasks.exe", "/run /tn SilvanEyeWorld")
                    { UseShellExecute = true, Verb = "runas", WindowStyle = ProcessWindowStyle.Hidden });
            }
            catch (Win32Exception) { /* the person said no */ }
        }

        // ------------------------------------------------------------- closing
        protected override void OnClosing(CancelEventArgs e)
        {
            base.OnClosing(e);
            if (CloseWithoutAsking || _tabs.Count == 0) return;
            e.Cancel = true;
            if (!_asking) _ = AskAndClose();
        }

        public async Task<bool> NothingUnsaved()
        {
            foreach (BrowserTab tab in _tabs.ToList())
                if (!await MayClose(tab)) return false;
            return true;
        }

        async Task AskAndClose()
        {
            _asking = true;
            try
            {
                if (!await NothingUnsaved()) return;
                CoreWebView2 core = _tabs.Select(t => t.Core).FirstOrDefault(c => c != null);
                if (Number > 0 && core != null)
                    await Task.WhenAny(core.Profile.ClearBrowsingDataAsync(CoreWebView2BrowsingDataKinds.Cookies), Task.Delay(3000));
            }
            catch (Exception e) when (e is COMException || e is InvalidOperationException || e is ObjectDisposedException)
            {
                /* closing anyway; the next window with this number clears it as it opens */
            }
            finally { _asking = false; }
            CloseWithoutAsking = true;
            _ = Dispatcher.InvokeAsync(Close);
        }

        protected override void OnClosed(EventArgs e)
        {
            _closed = true;
            foreach (BrowserTab tab in _tabs) tab.View.Dispose();
            base.OnClosed(e);
        }

        // ------------------------------------------------------ buttons and keys
        void NewTabClick(object sender, RoutedEventArgs e) => _ = OpenTab(Server.Home.AbsoluteUri);
        void NewWindowClick(object sender, RoutedEventArgs e) => App.Current.NewWindow();
        void BackClick(object sender, RoutedEventArgs e) => Selected?.Core?.GoBack();
        void ReloadClick(object sender, RoutedEventArgs e) => Selected?.Core?.Reload();
        void StripSizeChanged(object sender, SizeChangedEventArgs e) => FitTabs();
        void CloseTabClick(object sender, RoutedEventArgs e) => _ = CloseTab((BrowserTab)((FrameworkElement)sender).DataContext);

        void TabMouseUp(object sender, MouseButtonEventArgs e)
        {
            if (e.ChangedButton == MouseButton.Middle) _ = CloseTab((BrowserTab)((FrameworkElement)sender).DataContext);
        }

        void TabSelected(object sender, SelectionChangedEventArgs e)
        {
            foreach (BrowserTab tab in _tabs) tab.View.Visibility = tab == Selected ? Visibility.Visible : Visibility.Hidden;
            BackButton.IsEnabled = Selected?.Core?.CanGoBack == true;
            ShowTitle();
            Dispatcher.InvokeAsync(() => Selected?.View.Focus());
        }

        /// <summary>Also called for keys pressed inside a page; the rest (Ctrl+P, F5, zoom, find) the page view does itself.</summary>
        void Shortcuts(object sender, KeyEventArgs e)
        {
            if ((Keyboard.Modifiers & ModifierKeys.Control) == 0 || (Keyboard.Modifiers & ModifierKeys.Alt) != 0) return;
            bool shift = (Keyboard.Modifiers & ModifierKeys.Shift) != 0;
            if (e.Key == Key.T && !shift) _ = OpenTab(Server.Home.AbsoluteUri);
            else if (e.Key == Key.N && !shift) App.Current.NewWindow();
            else if ((e.Key == Key.W && !shift) || e.Key == Key.F4) { if (Selected != null) _ = CloseTab(Selected); }
            else if (e.Key == Key.Tab && _tabs.Count > 0)
                TabList.SelectedIndex = (TabList.SelectedIndex + (shift ? _tabs.Count - 1 : 1)) % _tabs.Count;
            else if (e.Key >= Key.D1 && e.Key <= Key.D9 && !shift)
                TabList.SelectedIndex = e.Key == Key.D9 ? _tabs.Count - 1 : Math.Min(e.Key - Key.D1, _tabs.Count - 1);
            else return;
            e.Handled = true;
        }
    }
}
