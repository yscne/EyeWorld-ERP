using System;
using System.Collections.Generic;
using System.Net.Http;
using System.Threading.Tasks;
using System.Web.Script.Serialization;

namespace SilvanEyeWorld
{
    /// <summary>The server on this computer (OptiFlow.exe), which runs in the background.</summary>
    static class Server
    {
        public static readonly Uri Home = new Uri("http://127.0.0.1:8001/");
        static readonly HttpClient Http = new HttpClient { Timeout = TimeSpan.FromSeconds(3) };
        static Uri _main;

        /// <summary>On a shop computer: the main computer. Null on the main computer.</summary>
        public static Uri Main => _main;
        public static bool IsShop { get; private set; }

        public static async Task<bool> IsUp()
        {
            try
            {
                var answer = await Health(Home);
                if (answer == null || !answer.ContainsKey("mode")) return false;    // some other program
                IsShop = answer["mode"] as string == "shop";
                _main = answer.TryGetValue("main_url", out object url) &&
                        Uri.TryCreate(url as string, UriKind.Absolute, out Uri main) ? main : null;
                return true;
            }
            catch (Exception e) when (e is HttpRequestException || e is TaskCanceledException ||
                                      e is ArgumentException || e is InvalidOperationException)
            {
                return false;
            }
        }

        static async Task<Dictionary<string, object>> Health(Uri computer) =>
            new JavaScriptSerializer().Deserialize<Dictionary<string, object>>(await Http.GetStringAsync(new Uri(computer, "/healthz")));

        /// <summary>The version the main computer runs; null when it cannot be reached or is too old to say.</summary>
        public static async Task<Version> MainVersion()
        {
            try
            {
                var answer = _main == null ? null : await Health(_main);
                return answer != null && answer.TryGetValue("version", out object v) &&
                       Version.TryParse(v as string, out Version version) ? version : null;
            }
            catch (Exception e) when (e is HttpRequestException || e is TaskCanceledException ||
                                      e is ArgumentException || e is InvalidOperationException)
            {
                return null;
            }
        }

        public static bool IsWeb(string address) =>
            Uri.TryCreate(address, UriKind.Absolute, out Uri u) && (u.Scheme == "http" || u.Scheme == "https");

        /// <summary>This computer's pages and the main computer's. Anything else belongs in the web browser.</summary>
        public static bool IsOurs(string address) =>
            IsWeb(address) && (Same(new Uri(address), Home) || Same(new Uri(address), _main));

        public static bool IsHere(string address) => IsWeb(address) && Same(new Uri(address), Home);

        static bool Same(Uri a, Uri b) => b != null && a.Scheme == b.Scheme && a.Authority == b.Authority;
    }
}
