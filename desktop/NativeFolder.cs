using System;
using System.Runtime.InteropServices;

// IFileOpenDialog in FOS_PICKFOLDERS mode, with the system path bar and recent locations.
internal static class NativeFolder {
    [ComImport,Guid("42F85136-DB7E-439C-85F1-E4075D135FC8"),InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IFileDialog {
        [PreserveSig] int Show(IntPtr hwnd);
        void SetFileTypes(uint n,IntPtr spec);
        void SetFileTypeIndex(uint i);
        void GetFileTypeIndex(out uint i);
        void Advise(IntPtr sink,out uint i);
        void Unadvise(uint i);
        void SetOptions(uint options);
        void GetOptions(out uint options);
        void SetDefaultFolder(IShellItem folder);
        void SetFolder(IShellItem folder);
        void GetFolder(out IShellItem folder);
        void GetCurrentSelection(out IShellItem item);
        void SetFileName([MarshalAs(UnmanagedType.LPWStr)] string name);
        void GetFileName(out IntPtr name);
        void SetTitle([MarshalAs(UnmanagedType.LPWStr)] string title);
        void SetOkButtonLabel([MarshalAs(UnmanagedType.LPWStr)] string name);
        void SetFileNameLabel([MarshalAs(UnmanagedType.LPWStr)] string name);
        void GetResult(out IShellItem item);
    }
    [ComImport,Guid("43826D1E-E718-42EE-BC55-A1E261C37BFE"),InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IShellItem {
        void BindToHandler(IntPtr ptr,ref Guid handler,ref Guid riid,out IntPtr result);
        void GetParent(out IShellItem parent);
        void GetDisplayName(uint type,out IntPtr name);
    }
    public static string Pick(IntPtr window,string title) {
        var type=Type.GetTypeFromCLSID(new Guid("DC1C5A9C-E88A-4DDE-A5A1-60F82A20AEF7"));
        var picker=(IFileDialog)Activator.CreateInstance(type);
        IShellItem item=null;
        IntPtr name=IntPtr.Zero;
        try{
            uint opt;picker.GetOptions(out opt);
            picker.SetOptions(opt|0x20u|0x40u|0x800u|0x2000000u);
            picker.SetTitle(title);
            int status=picker.Show(window);
            if(status==unchecked((int)0x800704C7))return null;
            Marshal.ThrowExceptionForHR(status);
            picker.GetResult(out item);
            item.GetDisplayName(0x80058000u,out name);
            return Marshal.PtrToStringUni(name);
        }finally{
            if(name!=IntPtr.Zero)Marshal.FreeCoTaskMem(name);
            if(item!=null)Marshal.ReleaseComObject(item);
            Marshal.ReleaseComObject(picker);
        }
    }
}
