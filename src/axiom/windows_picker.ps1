$ErrorActionPreference = 'Stop'

Add-Type -ReferencedAssemblies System.Windows.Forms -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
using System.Windows.Forms;

public static class AxiomFolderPicker
{
    private const uint PickFolders = 0x00000020;
    private const uint ForceFilesystem = 0x00000040;
    private const uint PathMustExist = 0x00000800;
    private const uint DontAddToRecent = 0x02000000;
    private const uint FilesystemPath = 0x80058000;
    private const int Cancelled = unchecked((int)0x800704C7);

    [ComImport, Guid("42f85136-db7e-439c-85f1-e4075d135fc8")]
    [InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    private interface IFileDialog
    {
        // Keep the native method order through GetResult for COM vtable calls.
        [PreserveSig] int Show(IntPtr owner);
        void SetFileTypes(uint count, IntPtr filters);
        void SetFileTypeIndex(uint index);
        void GetFileTypeIndex(out uint index);
        void Advise(IntPtr events, out uint cookie);
        void Unadvise(uint cookie);
        void SetOptions(uint options);
        void GetOptions(out uint options);
        void SetDefaultFolder(IShellItem folder);
        void SetFolder(IShellItem folder);
        void GetFolder(out IShellItem folder);
        void GetCurrentSelection(out IShellItem item);
        void SetFileName([MarshalAs(UnmanagedType.LPWStr)] string name);
        void GetFileName(out IntPtr name);
        void SetTitle([MarshalAs(UnmanagedType.LPWStr)] string title);
        void SetOkButtonLabel([MarshalAs(UnmanagedType.LPWStr)] string label);
        void SetFileNameLabel([MarshalAs(UnmanagedType.LPWStr)] string label);
        void GetResult(out IShellItem item);
    }

    [ComImport, Guid("43826d1e-e718-42ee-bc55-a1e261c37bfe")]
    [InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    private interface IShellItem
    {
        void BindToHandler(IntPtr context, ref Guid handler, ref Guid iid, out IntPtr result);
        void GetParent(out IShellItem parent);
        void GetDisplayName(uint format, out IntPtr name);
    }

    [DllImport("shell32.dll", CharSet = CharSet.Unicode, ExactSpelling = true, PreserveSig = false)]
    private static extern void SHCreateItemFromParsingName(
        string path, IntPtr context, ref Guid iid, out IShellItem item);

    public static string Show()
    {
        var dialog = (IFileDialog)Activator.CreateInstance(Type.GetTypeFromCLSID(
            new Guid("dc1c5a9c-e88a-4dde-a5a1-60f82a20aef7")));
        uint options;
        dialog.GetOptions(out options);
        dialog.SetOptions(options | PickFolders | ForceFilesystem | PathMustExist | DontAddToRecent);
        dialog.SetTitle("Choose an AXIOM project folder");
        dialog.SetOkButtonLabel("Use this folder");

        var desktopPath = Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory);
        if (String.IsNullOrEmpty(desktopPath))
            throw new InvalidOperationException("The signed-in user's Desktop is unavailable.");
        var iid = typeof(IShellItem).GUID;
        IShellItem desktop;
        SHCreateItemFromParsingName(desktopPath, IntPtr.Zero, ref iid, out desktop);
        dialog.SetFolder(desktop);

        // Own the dialog with a transparent tool window in this desktop session.
        using (var owner = new Form())
        {
            owner.ShowInTaskbar = false;
            owner.TopMost = true;
            owner.Opacity = 0;
            owner.FormBorderStyle = FormBorderStyle.None;
            owner.Width = 1;
            owner.Height = 1;
            owner.Show();
            int status = dialog.Show(owner.Handle);
            if (status == Cancelled)
                return null;
            Marshal.ThrowExceptionForHR(status);
        }

        IShellItem result;
        dialog.GetResult(out result);
        IntPtr path;
        result.GetDisplayName(FilesystemPath, out path);
        try { return Marshal.PtrToStringUni(path); }
        finally { Marshal.FreeCoTaskMem(path); }
    }
}
'@

[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$folder = [AxiomFolderPicker]::Show()
if ($null -eq $folder) {
    [Console]::WriteLine('null')
} else {
    [Console]::WriteLine((ConvertTo-Json -InputObject $folder -Compress))
}
