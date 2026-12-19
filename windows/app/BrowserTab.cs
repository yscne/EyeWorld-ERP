using System.ComponentModel;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.Wpf;

namespace SilvanEyeWorld
{
    public sealed class BrowserTab : INotifyPropertyChanged
    {
        string _title = "New tab";

        public WebView2 View { get; } = new WebView2();
        public CoreWebView2 Core => View.CoreWebView2;

        /// <summary>Where this tab is heading, and the last page that opened properly.</summary>
        public string Going { get; set; }
        public string LastGood { get; set; }

        /// <summary>Going back to LastGood after the server was away.</summary>
        public bool Returning { get; set; }

        public string Title
        {
            get => _title;
            set { _title = value; PropertyChanged?.Invoke(this, new PropertyChangedEventArgs(nameof(Title))); }
        }

        public event PropertyChangedEventHandler PropertyChanged;
    }
}
