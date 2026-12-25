using System;
using System.Collections;
using System.Collections.Generic;
using System.ComponentModel;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.IO.Compression;
using System.Linq;
using System.Runtime.InteropServices;
using System.Text.RegularExpressions;
using System.Web.Script.Serialization;

namespace SilvanEyeWorld
{
    /// <summary>Puts frame tags on the label printer for our pages (optiflow/static/js/tag-print.js).
    ///
    /// A web page cannot do it: the browser turns a page that is wider than high on its side and takes whatever
    /// paper the printer is set to, so tags land across two stickers. Here a page is exactly one sticker, the
    /// printer's driver has to confirm that size first, and the server's picture goes on it dot for dot.</summary>
    static class LabelPrinter
    {
        /// <summary>Something the person can do something about: the page shows these words.</summary>
        sealed class Refused : Exception
        {
            public Refused(string why) : base(why) { }
        }

        sealed class Printer
        {
            public string Name, Port, Driver, Problem;
        }

        /// <summary>The page a printer is set to, in its own dots. Left and Top: the edge it cannot print on.</summary>
        sealed class Page
        {
            public byte[] Settings;         // a DEVMODE
            public int Wide, High, Left, Top, DpiX, DpiY;
            public bool Pictures;           // false for Windows' "Generic / Text Only"
            public double WideMm => Wide * 25.4 / DpiX;
            public double HighMm => High * 25.4 / DpiY;
        }

        static readonly object Turn = new object();         // tabs ask at the same time; printers are dealt with one by one
        static readonly JavaScriptSerializer Json = new JavaScriptSerializer { MaxJsonLength = int.MaxValue };
        static string _jobOn;                               // the last job sent, for the Stop button
        static int _job;

        // ------------------------------------------------------------ messages
        /// <summary>Answers one message from a page. Never throws: a printer's driver can fail in any way,
        /// and that must not close the window somebody works in.</summary>
        public static string Answer(string message)
        {
            lock (Turn)
            {
                object id = null;
                try
                {
                    var ask = Json.Deserialize<Dictionary<string, object>>(message);
                    id = ask["id"];
                    Dictionary<string, object> answer = Do(ask);
                    answer["id"] = id;
                    return Json.Serialize(answer);
                }
                catch (Exception e)
                {
                    string why = e is Refused ? e.Message : "The label printer could not be used: " + e.Message;
                    return Json.Serialize(new Dictionary<string, object> { ["id"] = id, ["error"] = why });
                }
            }
        }

        static Dictionary<string, object> Do(Dictionary<string, object> ask)
        {
            string name = ask.TryGetValue("printer", out object printer) ? printer as string : null;
            double paper = Number(ask, "paper"), height = Number(ask, "height");
            var answer = new Dictionary<string, object>();
            switch (ask["op"] as string)
            {
                case "printers":
                    List<string> all = Installed(false);
                    string usual = Kept().TryGetValue("printer", out object kept) ? kept as string : null;
                    if (!all.Contains(usual)) usual = Guess();
                    answer["printers"] = all;
                    answer["chosen"] = usual == null ? null : Describe(usual, paper, height);
                    break;
                case "choose":
                    Keep(name, null);
                    answer["chosen"] = Describe(name, paper, height);
                    break;
                case "move":
                    Keep(name, new Dictionary<string, object> { ["right"] = Number(ask, "right"), ["down"] = Number(ask, "down") });
                    break;
                case "setup":
                    Process.Start(new ProcessStartInfo("rundll32.exe", "printui.dll,PrintUIEntry /e /n \"" + name.Replace("\"", "") + "\"")
                        { UseShellExecute = false });
                    break;
                case "print":
                    Printer on = Details(name);
                    Print(on, (Dictionary<string, object>)ask["job"]);
                    Keep(name, null);
                    answer["printer"] = name;
                    answer["problem"] = on.Problem;
                    break;
                case "stop":
                    if (_job == 0 || !Open(_jobOn, p => SetJob(p, _job, 0, IntPtr.Zero, DeleteJob)))
                        throw new Refused("Too late to stop them: the printer already has them all. Switch it off to stop it now.");
                    break;
                default:
                    throw new Refused("This page needs a newer Silvan Eye World app. Update the app on this computer.");
            }
            return answer;
        }

        static double Number(Dictionary<string, object> values, string name) =>
            values != null && values.TryGetValue(name, out object n) && n != null ? Convert.ToDouble(n, CultureInfo.InvariantCulture) : 0;

        static Dictionary<string, object> Describe(string name, double paper, double height)
        {
            Dictionary<string, object> moved = Moved(name);
            var said = new Dictionary<string, object>
            {
                ["name"] = name, ["ok"] = false, ["dpi"] = 0, ["right"] = Number(moved, "right"), ["down"] = Number(moved, "down"),
            };
            try
            {
                Printer printer = Details(name);
                said["dpi"] = OneSticker(printer, paper, height).DpiX;
                said["problem"] = printer.Problem;
                said["ok"] = true;
            }
            catch (Exception e) when (e is Refused || e is Win32Exception) { said["why"] = e.Message; }
            return said;
        }

        // ------------------------------------------- what is kept on this computer
        static readonly string KeptIn = Path.Combine(
            Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "SilvanEyeWorld", "label-printer.json");

        /// <summary>The printer that holds the stickers, and how far each printer's print is moved (mm).</summary>
        static Dictionary<string, object> Kept()
        {
            try
            {
                return Json.Deserialize<Dictionary<string, object>>(File.ReadAllText(KeptIn)) ?? new Dictionary<string, object>();
            }
            catch (Exception e) when (e is IOException || e is UnauthorizedAccessException || e is ArgumentException || e is InvalidOperationException)
            {
                return new Dictionary<string, object>();        // nothing kept yet, or not readable any more
            }
        }

        static Dictionary<string, object> Moves(Dictionary<string, object> kept) =>
            kept.TryGetValue("moves", out object moves) && moves is Dictionary<string, object> known ? known : new Dictionary<string, object>();

        static Dictionary<string, object> Moved(string name) =>
            Moves(Kept()).TryGetValue(name, out object move) ? move as Dictionary<string, object> : null;

        static void Keep(string name, Dictionary<string, object> move)
        {
            Dictionary<string, object> kept = Kept(), moves = Moves(kept);
            if (move != null) moves[name] = move;
            kept["printer"] = name;
            kept["moves"] = moves;
            Directory.CreateDirectory(Path.GetDirectoryName(KeptIn));
            File.WriteAllText(KeptIn, Json.Serialize(kept));
        }

        // --------------------------------------------------- printers in Windows
        /// <summary>Makes of label printers, and what people call them.</summary>
        static readonly Regex LabelPrinters = new Regex(
            @"\b(TSC|TTP|TDP|TE\d{3}|Zebra|ZDesigner|ZD\d{3}|G[CKTX]\d{3}|Argox|Godex|SATO|Citizen|Postek|Bixolon|Datamax|Intermec|Honeywell|LP ?4\d)|label|barcode|sticker",
            RegexOptions.IgnoreCase);

        /// <summary>The label printer, when it is plain which one that is.</summary>
        static string Guess()
        {
            var likely = new List<string>();
            foreach (string name in Installed(true))
            {
                try
                {
                    if (LabelPrinters.IsMatch(name + " " + Details(name).Driver)) likely.Add(name);
                }
                catch (Exception e) when (e is Refused || e is Win32Exception) { /* a printer that does not answer is not it */ }
            }
            return likely.Count == 1 ? likely[0] : null;
        }

        /// <summary>Names of the printers; onlyHere: without those of other computers.</summary>
        static List<string> Installed(bool onlyHere)
        {
            const int LocalAndConnected = 2 | 4, Each = 24;     // bytes of a PRINTER_INFO_4: name, server, attributes
            var found = new List<string>();
            EnumPrinters(LocalAndConnected, null, 4, IntPtr.Zero, 0, out int size, out int count);
            if (size == 0) return found;
            IntPtr list = Marshal.AllocHGlobal(size);
            try
            {
                if (!EnumPrinters(LocalAndConnected, null, 4, list, size, out size, out count)) throw new Win32Exception();
                for (int i = 0; i < count; i++)
                    if (!onlyHere || (Marshal.ReadInt32(list, i * Each + 16) & 0x40) != 0)
                        found.Add(Marshal.PtrToStringUni(Marshal.ReadIntPtr(list, i * Each)));
            }
            finally { Marshal.FreeHGlobal(list); }
            return found;
        }

        static T Open<T>(string name, Func<IntPtr, T> use)
        {
            if (string.IsNullOrEmpty(name) || !OpenPrinter(name, out IntPtr printer, IntPtr.Zero))
                throw new Refused("Windows cannot open the printer " + name + ". Check that it is still installed, or choose another one.");
            try { return use(printer); }
            finally { ClosePrinter(printer); }
        }

        static Printer Details(string name) => Open(name, printer =>
        {
            GetPrinter(printer, 2, IntPtr.Zero, 0, out int size);
            IntPtr info = Marshal.AllocHGlobal(size);
            try
            {
                if (!GetPrinter(printer, 2, info, size, out size)) throw new Win32Exception();
                // places in a PRINTER_INFO_2 of a 64-bit program, which this app always is
                string Text(int at) => Marshal.PtrToStringUni(Marshal.ReadIntPtr(info, at)) ?? "";
                int attributes = Marshal.ReadInt32(info, 104), status = Marshal.ReadInt32(info, 124);
                return new Printer
                {
                    Name = name, Port = Text(24), Driver = Text(32),
                    Problem = (attributes & 0x400) != 0 || (status & 0x80) != 0 ? "Windows says this printer is offline. Switch it on and check its cable."
                            : (status & 0x1) != 0 ? "This printer is paused in Windows. Open its queue in Windows and choose Resume."
                            : (status & 0x10) != 0 ? "Windows says this printer is out of stickers."
                            : (status & 0x400000) != 0 ? "Windows says this printer is open. Close its cover."
                            : null,
                };
            }
            finally { Marshal.FreeHGlobal(info); }
        });

        // ------------------------------------------------ a page of one sticker
        /// <summary>The printer's settings for pages of one sticker, once its driver has agreed to that size.</summary>
        static Page OneSticker(Printer printer, double paper, double height) => Open(printer.Name, handle =>
        {
            int size = DocumentProperties(IntPtr.Zero, handle, printer.Name, null, null, 0);
            var usual = new byte[Math.Max(size, 256) * 2];      // some drivers write more than they ask for
            if (size <= 0 || DocumentProperties(IntPtr.Zero, handle, printer.Name, usual, null, Give) != Fine)
                throw new Refused("The printer's settings could not be read. Check in Windows that the printer works, then try again.");
            Page last = null;
            foreach (byte[] wanted in Ways(printer, usual, paper, height))
            {
                var agreed = new byte[usual.Length];
                if (DocumentProperties(IntPtr.Zero, handle, printer.Name, agreed, wanted, Take | Give) != Fine) continue;
                Page page = Measure(printer.Name, agreed);
                if (page == null) continue;
                if (!page.Pictures) throw new Refused("Windows uses this printer for text only, so it cannot print barcodes. Install the driver " +
                                                      "from the printer's maker, then choose it here.");
                if (Math.Abs(page.HighMm - height) <= 1 && page.WideMm >= paper - 6) return page;
                last = page;
            }
            string sticker = Size(paper, height);
            throw new Refused(last == null ? "The printer's driver did not answer. Check in Windows that the printer works, then try again."
                : "This printer is set to paper of " + Size(last.WideMm, last.HighMm) + " and does not take " + sticker + ". If it holds the " +
                  "stickers, press Printer settings and set its paper (stock) to " + sticker + ". If not, choose the label printer.");
        });

        static string Size(double wide, double high) => string.Format(CultureInfo.InvariantCulture, "{0:0.#} × {1:0.#} mm", wide, high);

        /// <summary>The usual settings with the page made one sticker. Drivers want a size of one's own announced in different
        /// ways; the first is how .NET programs do it. Then sizes on the printer's own list that match, and last its settings
        /// as they are, in case somebody already set them to the stickers.</summary>
        static IEnumerable<byte[]> Ways(Printer printer, byte[] usual, double paper, double height)
        {
            yield return With(usual, 0, paper, height);
            yield return With(usual, 256, paper, height);
            yield return With(usual, null, paper, height);
            foreach (int listed in Listed(printer, paper, height)) yield return With(usual, listed, 0, 0);
            yield return usual;
        }

        /// <summary>A copy of a DEVMODE set to upright pages of a size (mm), of a kind the driver knows, or both.</summary>
        static byte[] With(byte[] usual, int? kind, double paper, double height)
        {
            const int Orientation = 0x1, Kind = 0x2, Length = 0x4, Width = 0x8, Scale = 0x10, Copies = 0x100, Form = 0x10000;
            var settings = (byte[])usual.Clone();
            void Put(int at, int value) => BitConverter.GetBytes((short)value).CopyTo(settings, at);
            int has = BitConverter.ToInt32(settings, 72);
            Put(76, 1);
            if (kind != null) Put(78, kind.Value);
            Put(80, (int)Math.Round(height * 10));
            Put(82, (int)Math.Round(paper * 10));
            if ((has & Scale) != 0) Put(84, 100);
            if ((has & Copies) != 0) Put(86, 1);
            Array.Clear(settings, 102, 64);         // the name of the size it had
            has = has & ~(Kind | Length | Width | Form) | Orientation | (kind != null ? Kind : 0) | (paper > 0 ? Length | Width : 0);
            BitConverter.GetBytes(has).CopyTo(settings, 72);
            return settings;
        }

        /// <summary>Kinds of paper on the printer's own list that are as large as the sticker.</summary>
        static IEnumerable<int> Listed(Printer printer, double paper, double height)
        {
            const short Kinds = 2, Sizes = 3;
            int count = DeviceCapabilities(printer.Name, printer.Port, Kinds, null, IntPtr.Zero);
            if (count <= 0) yield break;
            byte[] kinds = new byte[count * 2], sizes = new byte[count * 8];
            if (DeviceCapabilities(printer.Name, printer.Port, Kinds, kinds, IntPtr.Zero) != count ||
                DeviceCapabilities(printer.Name, printer.Port, Sizes, sizes, IntPtr.Zero) != count) yield break;
            for (int i = 0; i < count; i++)
                if (Math.Abs(BitConverter.ToInt32(sizes, i * 8) / 10.0 - paper) <= 2 &&
                    Math.Abs(BitConverter.ToInt32(sizes, i * 8 + 4) / 10.0 - height) <= 1) yield return BitConverter.ToUInt16(kinds, i * 2);
        }

        /// <summary>The page the printer really makes with these settings.</summary>
        static Page Measure(string name, byte[] settings)
        {
            IntPtr dc = CreateIC("WINSPOOL", name, null, settings);
            if (dc == IntPtr.Zero) return null;
            try
            {
                return new Page
                {
                    Settings = settings, DpiX = GetDeviceCaps(dc, 88), DpiY = GetDeviceCaps(dc, 90), Wide = GetDeviceCaps(dc, 110),
                    High = GetDeviceCaps(dc, 111), Left = GetDeviceCaps(dc, 112), Top = GetDeviceCaps(dc, 113),
                    Pictures = (GetDeviceCaps(dc, 38) & 0x2000) != 0,
                };
            }
            finally { DeleteDC(dc); }
        }

        // ------------------------------------------------------------ printing
        static void Print(Printer printer, Dictionary<string, object> job)
        {
            int wide = (int)Number(job, "wide"), high = (int)Number(job, "high");
            double dpi = Number(job, "dpi");
            Page page = OneSticker(printer, Number(job, "paper"), Number(job, "height"));
            Dictionary<string, object> moved = Moved(printer.Name);
            // in the middle of the page, dot for dot when the picture was drawn for this printer
            int w = (int)Math.Round(wide * page.DpiX / dpi), h = (int)Math.Round(high * page.DpiY / dpi);
            int x = (page.Wide - w) / 2 - page.Left + (int)Math.Round(Number(moved, "right") * page.DpiX / 25.4);
            int y = (page.High - h) / 2 - page.Top + (int)Math.Round(Number(moved, "down") * page.DpiY / 25.4);
            byte[] about = About(wide, high);

            IntPtr dc = CreateDC("WINSPOOL", printer.Name, null, page.Settings);
            Must(dc != IntPtr.Zero);
            try
            {
                var name = new DocInfo { Size = Marshal.SizeOf(typeof(DocInfo)), Name = job["title"] as string, Output = null, Kind = null, Type = 0 };
                int number = StartDoc(dc, ref name);
                Must(number > 0);
                try
                {
                    foreach (var tag in ((IEnumerable)job["tags"]).OfType<Dictionary<string, object>>())
                    {
                        byte[] rows = Rows((string)tag["dots"], wide, high);
                        for (int left = Convert.ToInt32(tag["copies"]); left > 0; left--)
                        {
                            Must(StartPage(dc) > 0);
                            SetStretchBltMode(dc, 3);       // only matters when the picture was drawn for another printer
                            Must(StretchDIBits(dc, x, y, w, h, 0, 0, wide, high, rows, about, 0, SourceCopy) > 0);
                            Must(EndPage(dc) > 0);
                        }
                    }
                    Must(EndDoc(dc) > 0);
                }
                catch
                {
                    AbortDoc(dc);
                    throw;
                }
                _jobOn = printer.Name;
                _job = number;
            }
            finally { DeleteDC(dc); }
        }

        static void Must(bool fine)
        {
            if (fine) return;
            int error = Marshal.GetLastWin32Error();
            throw new Refused("The printer did not take the tags" + (error == 0 ? "" : " (" + new Win32Exception(error).Message + ")") +
                              ". Check that it is switched on and connected, then try again.");
        }

        /// <summary>A picture from the server (rows from the top, deflated) as Windows takes it: rows from the bottom,
        /// each a multiple of 4 bytes.</summary>
        static byte[] Rows(string dots, int wide, int high)
        {
            int row = (wide + 7) / 8, padded = (wide + 31) / 32 * 4;
            var rows = new byte[padded * high];
            using (var packed = new MemoryStream(Convert.FromBase64String(dots)))
            using (var picture = new DeflateStream(packed, CompressionMode.Decompress))
                for (int y = high - 1; y >= 0; y--)
                    for (int got = 0; got < row;)
                    {
                        int n = picture.Read(rows, y * padded + got, row - got);
                        if (n == 0) throw new Refused("A tag did not arrive whole. Reload the page and try again.");
                        got += n;
                    }
            return rows;
        }

        /// <summary>The BITMAPINFO of such a picture: one bit a dot, 0 is paper and 1 is ink.</summary>
        static byte[] About(int wide, int high)
        {
            var about = new byte[48];
            void Put(int at, int value) => BitConverter.GetBytes(value).CopyTo(about, at);
            Put(0, 40);
            Put(4, wide);
            Put(8, high);
            Put(12, 1 | 1 << 16);
            Put(32, 2);
            Put(40, 0xFFFFFF);
            return about;
        }

        // ------------------------------------------------------------- Windows
        const int Fine = 1, Give = 2, Take = 8, DeleteJob = 5, SourceCopy = 0x00CC0020;

        [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
        struct DocInfo
        {
            public int Size;
            public string Name, Output, Kind;
            public int Type;
        }

        [DllImport("winspool.drv", CharSet = CharSet.Unicode, SetLastError = true)]
        static extern bool EnumPrinters(int which, string on, int level, IntPtr into, int size, out int needed, out int count);
        [DllImport("winspool.drv", CharSet = CharSet.Unicode, SetLastError = true)]
        static extern bool OpenPrinter(string name, out IntPtr printer, IntPtr defaults);
        [DllImport("winspool.drv")]
        static extern bool ClosePrinter(IntPtr printer);
        [DllImport("winspool.drv", CharSet = CharSet.Unicode, SetLastError = true)]
        static extern bool GetPrinter(IntPtr printer, int level, IntPtr into, int size, out int needed);
        [DllImport("winspool.drv", CharSet = CharSet.Unicode, SetLastError = true)]
        static extern bool SetJob(IntPtr printer, int job, int level, IntPtr details, int command);
        [DllImport("winspool.drv", CharSet = CharSet.Unicode, SetLastError = true)]
        static extern int DocumentProperties(IntPtr window, IntPtr printer, string name, byte[] into, byte[] wanted, int mode);
        [DllImport("winspool.drv", CharSet = CharSet.Unicode, SetLastError = true)]
        static extern int DeviceCapabilities(string name, string port, short what, byte[] into, IntPtr settings);

        [DllImport("gdi32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        static extern IntPtr CreateIC(string driver, string printer, string port, byte[] settings);
        [DllImport("gdi32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        static extern IntPtr CreateDC(string driver, string printer, string port, byte[] settings);
        [DllImport("gdi32.dll")]
        static extern bool DeleteDC(IntPtr dc);
        [DllImport("gdi32.dll")]
        static extern int GetDeviceCaps(IntPtr dc, int what);
        [DllImport("gdi32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        static extern int StartDoc(IntPtr dc, ref DocInfo name);
        [DllImport("gdi32.dll", SetLastError = true)]
        static extern int EndDoc(IntPtr dc);
        [DllImport("gdi32.dll")]
        static extern int AbortDoc(IntPtr dc);
        [DllImport("gdi32.dll", SetLastError = true)]
        static extern int StartPage(IntPtr dc);
        [DllImport("gdi32.dll", SetLastError = true)]
        static extern int EndPage(IntPtr dc);
        [DllImport("gdi32.dll")]
        static extern int SetStretchBltMode(IntPtr dc, int mode);
        [DllImport("gdi32.dll", SetLastError = true)]
        static extern int StretchDIBits(IntPtr dc, int x, int y, int wide, int high, int fromX, int fromY, int fromWide, int fromHigh,
                                        byte[] rows, byte[] about, int colours, int how);
    }
}
