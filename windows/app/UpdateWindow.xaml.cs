using System;
using System.ComponentModel;
using System.Linq;
using System.Threading;
using System.Threading.Tasks;
using System.Windows;

namespace SilvanEyeWorld
{
    /// <summary>"New version available", with Update and Later. Work can go on while it is open.</summary>
    public partial class UpdateWindow : Window
    {
        readonly Updater _updater;
        readonly Update _update;
        readonly TaskCompletionSource<bool> _done = new TaskCompletionSource<bool>();
        CancellationTokenSource _stop;

        UpdateWindow(Updater updater, Update update)
        {
            _updater = updater;
            _update = update;
            InitializeComponent();
            Heading.Text = "Silvan Eye World " + update.Version + " is available";
            Message.Text = "Finish the sale on the screen first. Updating takes a few minutes: the app closes and opens again by " +
                           "itself, and everybody using this computer's data has to wait meanwhile. The data is backed up first.\n\n" +
                           "Windows will ask for permission: press Yes.";
        }

        /// <summary>Returns when the person chose Later or the update did not go through.</summary>
        internal static Task Offer(Updater updater, Update update)
        {
            var window = new UpdateWindow(updater, update);
            window.Owner = App.Current.Shells.FirstOrDefault(w => w.IsActive) ?? App.Current.Shells.FirstOrDefault();
            window.Show();
            return window._done.Task;
        }

        void LaterClick(object sender, RoutedEventArgs e) => Close();

        async void UpdateClick(object sender, RoutedEventArgs e)
        {
            UpdateButton.IsEnabled = false;
            try
            {
                if (!await App.Current.NothingUnsaved()) return;
                _stop = new CancellationTokenSource();
                LaterButton.Content = "Cancel";
                Heading.Text = "Downloading version " + _update.Version + "…";
                Progress.Visibility = Visibility.Visible;
                var progress = new Progress<double>(part =>
                {
                    Progress.Value = part;
                    if (part < 1) return;
                    Heading.Text = "Installing version " + _update.Version + "…";
                    LaterButton.IsEnabled = false;
                });
                int code = await _updater.Install(_update, progress, _stop.Token);
                Failed(code == 0 ? "Close Silvan Eye World and open it again to use the new version."
                                 : "It was not installed (code " + code + "). You can keep working with this version and try again.");
            }
            catch (OperationCanceledException) { Close(); }
            catch (Exception x) when (Updater.IsTrouble(x) || x is Win32Exception)
            {
                Failed(x.Message + "\n\nYou can keep working with this version and try again.");
            }
            finally { UpdateButton.IsEnabled = true; }
        }

        void Failed(string why)
        {
            Heading.Text = "Version " + _update.Version;
            Message.Text = why;
            Progress.Visibility = Visibility.Collapsed;
            LaterButton.Content = "Later";
            LaterButton.IsEnabled = true;
        }

        protected override void OnClosed(EventArgs e)
        {
            _stop?.Cancel();
            _done.TrySetResult(true);
            base.OnClosed(e);
        }
    }
}
