using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.IO.Pipes;
using System.Linq;
using System.Runtime.InteropServices;
using System.Threading;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Shell;
using Microsoft.Web.WebView2.Core;

namespace SilvanEyeWorld
{
    /// <summary>One process per Windows user holds every window; starting the app again hands over to it.</summary>
    public partial class App : Application
    {
        const string NewWindowOption = "--new-window";

        readonly string _id = "SilvanEyeWorld-" + Process.GetCurrentProcess().SessionId;
        Mutex _only;
        Task<CoreWebView2Environment> _environment;

        public static new App Current => (App)Application.Current;

        protected override void OnStartup(StartupEventArgs e)
        {
            base.OnStartup(e);
            bool newWindow = e.Args.Contains(NewWindowOption);
            _only = new Mutex(true, "Local\\" + _id, out bool first);
            if (!first)
            {
                HandOver(newWindow ? "new" : "show");
                Shutdown();
                return;
            }
            AddTaskbarMenu();
            _ = Task.Run(Listen);
            OpenWindow(newWindow ? 1 : 0);
            _ = new Updater().Watch();
        }

        /// <summary>The browser engine, shared by all windows. Its files belong to the Windows user.</summary>
        public Task<CoreWebView2Environment> Environment => _environment ??= CoreWebView2Environment.CreateAsync(
            null, Path.Combine(System.Environment.GetFolderPath(System.Environment.SpecialFolder.LocalApplicationData),
                               "SilvanEyeWorld", "WebView2"));

        public IEnumerable<ShellWindow> Shells => Windows.OfType<ShellWindow>();

        // ------------------------------------------------------------ windows
        /// <summary>Window 0 stays signed in. Every other number is a profile of its own that starts signed out.</summary>
        void OpenWindow(int number, string shop = null) => new ShellWindow(number, shop).Show();

        public async void NewWindow()
        {
            ShellWindow from = Shells.FirstOrDefault(w => w.IsActive) ?? Shells.FirstOrDefault();
            string shop = from == null ? null : await from.ChosenShop();
            int number = 1;
            while (Shells.Any(w => w.Number == number)) number++;
            OpenWindow(number, shop);
        }

        void ShowMain()
        {
            ShellWindow main = Shells.FirstOrDefault(w => w.Number == 0);
            if (main == null) { OpenWindow(0); return; }
            if (main.WindowState == WindowState.Minimized) main.WindowState = WindowState.Normal;
            main.Activate();
        }

        /// <summary>The browser engine itself stopped: its windows cannot be revived, so start afresh.</summary>
        public void StartAgain()
        {
            if (DateTime.Now - Process.GetCurrentProcess().StartTime < TimeSpan.FromSeconds(30))
            {
                MessageBox.Show("Silvan Eye World could not open its window. Restart the computer; if it happens again, " +
                                "run setup again.", "Silvan Eye World");
                System.Environment.Exit(1);
            }
            _only.Dispose();
            Process.Start(Process.GetCurrentProcess().MainModule.FileName);
            System.Environment.Exit(0);
        }

        /// <summary>Before an update closes everything: false when somebody wants to keep a page that is not saved.</summary>
        public async Task<bool> NothingUnsaved()
        {
            foreach (ShellWindow w in Shells.ToList())
                if (!await w.NothingUnsaved()) return false;
            return true;
        }

        protected override void OnSessionEnding(SessionEndingCancelEventArgs e)
        {
            foreach (ShellWindow w in Shells) w.CloseWithoutAsking = true;     // never hold up shutting down
            base.OnSessionEnding(e);
        }

        // ---------------------------------------------- started a second time
        [DllImport("user32.dll")] static extern bool AllowSetForegroundWindow(int processId);

        void HandOver(string what)
        {
            AllowSetForegroundWindow(-1);       // let the running copy come to the front
            try
            {
                using (var pipe = new NamedPipeClientStream(".", _id, PipeDirection.Out))
                {
                    pipe.Connect(5000);
                    using (var w = new StreamWriter(pipe)) w.Write(what);
                }
            }
            catch (Exception e) when (e is IOException || e is TimeoutException || e is UnauthorizedAccessException)
            {
                MessageBox.Show("Silvan Eye World is still starting or closing. Try again in a moment.", "Silvan Eye World");
            }
        }

        async Task Listen()
        {
            while (true)
            {
                try
                {
                    using (var pipe = new NamedPipeServerStream(_id, PipeDirection.In, 1, PipeTransmissionMode.Byte,
                                                                PipeOptions.Asynchronous))
                    {
                        await pipe.WaitForConnectionAsync();
                        using (var r = new StreamReader(pipe))
                        {
                            string what = await r.ReadToEndAsync();
                            _ = Dispatcher.InvokeAsync(() => { if (what == "new") NewWindow(); else ShowMain(); });
                        }
                    }
                }
                catch (IOException) { await Task.Delay(200); }
            }
        }

        void AddTaskbarMenu()
        {
            var list = new JumpList();
            list.JumpItems.Add(new JumpTask
            {
                Title = "New window", Description = "Open a window with its own sign-in",
                ApplicationPath = Process.GetCurrentProcess().MainModule.FileName, Arguments = NewWindowOption,
            });
            JumpList.SetJumpList(this, list);
        }
    }
}
