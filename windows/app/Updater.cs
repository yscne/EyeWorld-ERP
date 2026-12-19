using System;
using System.Collections;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Net.Http;
using System.Net.NetworkInformation;
using System.Reflection;
using System.Security.Cryptography;
using System.Threading;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using Microsoft.Win32;

namespace SilvanEyeWorld
{
    /// <summary>A published setup file that is newer than this app.</summary>
    sealed class Update
    {
        public Version Version;
        public string Address, Sha256;
        public long Size;
    }

    /// <summary>Looks for a newer release on GitHub and offers it. Nothing is downloaded or installed
    /// until somebody presses Update and then agrees when Windows asks.</summary>
    sealed class Updater
    {
        const string Releases = "https://api.github.com/repos/yscne/EyeWorld-ERP/releases/latest";
        const string Files = "https://github.com/yscne/EyeWorld-ERP/releases/download/";
        static readonly TimeSpan Usual = TimeSpan.FromHours(4), Offline = TimeSpan.FromMinutes(1);

        static readonly HttpClient Http = MakeClient();
        readonly SemaphoreSlim _online = new SemaphoreSlim(0, 1);
        readonly string _releases = Releases, _files = Files;
        DateTime _reached = DateTime.MinValue, _notBefore = DateTime.MinValue;

        static HttpClient MakeClient()
        {
            var http = new HttpClient { Timeout = Timeout.InfiniteTimeSpan };
            http.DefaultRequestHeaders.UserAgent.ParseAdd("SilvanEyeWorld");
            return http;
        }

        public Updater()
        {
            // The release checks put an address of their own here. Only an administrator can write it.
            using (RegistryKey machine = RegistryKey.OpenBaseKey(RegistryHive.LocalMachine, RegistryView.Registry64))
            using (RegistryKey key = machine.OpenSubKey(@"SOFTWARE\SilvanEyeWorld"))
                if (key?.GetValue("UpdateFeed") is string feed)
                {
                    _releases = feed;
                    _files = new Uri(new Uri(feed), "/").AbsoluteUri;
                }
            NetworkChange.NetworkAddressChanged += (s, e) =>
            {
                if (DateTime.Now - _reached < TimeSpan.FromMinutes(10)) return;
                try { _online.Release(); } catch (SemaphoreFullException) { /* already about to look */ }
            };
        }

        /// <summary>Runs for as long as the app is open.</summary>
        public async Task Watch()
        {
            await Task.Delay(TimeSpan.FromSeconds(15));
            while (true)
            {
                bool reached = false;
                try
                {
                    Update update = await Find();
                    reached = true;
                    _reached = DateTime.Now;
                    if (update != null && DateTime.Now > _notBefore && await MainIsReady(update))
                    {
                        await UpdateWindow.Offer(this, update);
                        _notBefore = DateTime.Now.AddHours(20);     // "Later" means tomorrow, or the next time the app opens
                    }
                }
                catch (Exception e) when (IsTrouble(e)) { /* no internet, or not a proper answer: look again later */ }
                // without internet look every minute, so it is noticed soon after the connection is back
                if (await _online.WaitAsync(reached ? Usual : Offline)) await Task.Delay(TimeSpan.FromSeconds(5));
            }
        }

        public static bool IsTrouble(Exception e) =>
            e is HttpRequestException || e is OperationCanceledException || e is IOException || e is InvalidDataException ||
            e is ArgumentException || e is InvalidOperationException || e is UnauthorizedAccessException;

        /// <summary>The shops take changes from the main computer, so it has to run the new version first.</summary>
        static async Task<bool> MainIsReady(Update update)
        {
            if (!await Server.IsUp()) return false;
            return !Server.IsShop || await Server.MainVersion() is Version main && main >= update.Version;
        }

        async Task<Update> Find()
        {
            using (var limit = new CancellationTokenSource(TimeSpan.FromSeconds(30)))
            using (HttpResponseMessage answer = await Http.GetAsync(_releases, limit.Token))
            {
                if (!answer.IsSuccessStatusCode) return null;       // reached, but nothing to offer
                var release = new JavaScriptSerializer().Deserialize<Dictionary<string, object>>(await answer.Content.ReadAsStringAsync());
                if (release == null || !Version.TryParse((Text(release, "tag_name") ?? "").TrimStart('v'), out Version version)) return null;
                if (version <= Assembly.GetExecutingAssembly().GetName().Version) return null;
                if (!release.TryGetValue("assets", out object assets) || !(assets is IEnumerable list)) return null;
                foreach (var file in list.OfType<Dictionary<string, object>>())
                {
                    string address = Text(file, "browser_download_url") ?? "", digest = Text(file, "digest") ?? "";
                    if (!(Text(file, "name") ?? "").StartsWith("SilvanEyeWorld-Setup-") || !address.EndsWith(".exe")) continue;
                    if (!address.StartsWith(_files, StringComparison.Ordinal) || !digest.StartsWith("sha256:")) continue;
                    return new Update { Version = version, Address = address, Sha256 = digest.Substring(7),
                                        Size = Convert.ToInt64(file["size"]) };
                }
                return null;        // still being published, or a release without a setup file
            }
        }

        static string Text(Dictionary<string, object> from, string name) => from.TryGetValue(name, out object v) ? v as string : null;

        /// <summary>Downloads the setup file, checks it is the published one, and runs it. Setup closes this app and
        /// opens the new one; this returns only when that did not happen, with setup's exit code.</summary>
        public async Task<int> Install(Update update, IProgress<double> progress, CancellationToken stop)
        {
            string folder = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "SilvanEyeWorld", "Update");
            Directory.CreateDirectory(folder);
            foreach (string old in Directory.GetFiles(folder))
                try { File.Delete(old); } catch (IOException) { /* still in use; it has another name */ }
            string path = Path.Combine(folder, "Setup-" + update.Version + "-" + Guid.NewGuid().ToString("N").Substring(0, 8) + ".exe");

            using (HttpResponseMessage answer = await Http.GetAsync(update.Address, HttpCompletionOption.ResponseHeadersRead, stop))
            {
                answer.EnsureSuccessStatusCode();
                using (Stream from = await answer.Content.ReadAsStreamAsync())
                using (FileStream to = File.Create(path))
                {
                    var block = new byte[1 << 16];
                    long done = 0;
                    while (true)
                    {
                        Task<int> read = from.ReadAsync(block, 0, block.Length);
                        if (await Task.WhenAny(read, Task.Delay(TimeSpan.FromMinutes(1), stop)) != read)
                        {
                            stop.ThrowIfCancellationRequested();
                            throw new IOException("The download stopped. Check the internet connection.");
                        }
                        int n = await read;
                        if (n == 0) break;
                        await to.WriteAsync(block, 0, n, stop);
                        done += n;
                        if (done > update.Size) break;
                        progress.Report((double)done / update.Size);
                    }
                }
            }

            Process setup;
            // held open for reading until setup runs, so that what was checked is what runs
            using (var file = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.Read))
            {
                string got = await Task.Run(() =>
                {
                    using (SHA256 sha = SHA256.Create()) return BitConverter.ToString(sha.ComputeHash(file)).Replace("-", "");
                });
                if (!got.Equals(update.Sha256, StringComparison.OrdinalIgnoreCase))
                    throw new InvalidDataException("The downloaded file is not the published one, so it was not installed.");
                setup = Process.Start(new ProcessStartInfo(path, "/SILENT /NORESTART /REOPEN=1") { UseShellExecute = true });
            }
            return await Task.Run(() => { setup.WaitForExit(); return setup.ExitCode; });
        }
    }
}
