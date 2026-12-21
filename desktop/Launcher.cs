using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Linq;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using System.Web.Script.Serialization;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;
using Msg = System.Collections.Generic.Dictionary<string,object>;

[assembly: System.Reflection.AssemblyTitle("标小净")]
[assembly: System.Reflection.AssemblyProduct("标小净")]
[assembly: System.Reflection.AssemblyVersion("1.4.2.0")]
[assembly: System.Reflection.AssemblyFileVersion("1.4.2.0")]

internal sealed class Window : Form {
    readonly string home = AppDomain.CurrentDomain.BaseDirectory;
    readonly string temp = Path.Combine(Path.GetTempPath(),"BP-"+Guid.NewGuid().ToString("N").Substring(0,16));
    readonly JavaScriptSerializer json = new JavaScriptSerializer { MaxJsonLength = int.MaxValue };
    readonly WebView2 web = new WebView2 { Dock=DockStyle.Fill };
    string stop { get {return Path.Combine(temp,"cancel");} }
    Process engine;
    string output, selectedCopy, backup;
    string[] paths;
    bool closing, busy, authorized;
    public Window() {
        Text="标小净 1.4.2";
        BackColor=Color.White;
        Icon=Icon.ExtractAssociatedIcon(Application.ExecutablePath);
        StartPosition=FormStartPosition.CenterScreen;
        AutoScaleMode=AutoScaleMode.Dpi;
        AutoScaleDimensions=new SizeF(96,96);
        ClientSize=new Size(864,640);
        MinimumSize=new Size(540,490);
        Controls.Add(web);
        Shown+=Start;
        FormClosing+=OnClose;
#if TEST
        Opacity=0;ShowInTaskbar=false;
#endif
    }
    async void Start(object s,EventArgs e) {
        try {
            Directory.CreateDirectory(temp);
            var options=new CoreWebView2EnvironmentOptions("--disable-background-networking --disable-sync --no-first-run --disable-features=Translate");
            var env=await CoreWebView2Environment.CreateAsync(null,Path.Combine(temp,"view"),options);
            await web.EnsureCoreWebView2Async(env);
            var w=web.CoreWebView2;
            var cfg=w.Settings;
            cfg.AreDevToolsEnabled=false;
            cfg.AreDefaultContextMenusEnabled=false;
            cfg.AreBrowserAcceleratorKeysEnabled=false;
            cfg.IsStatusBarEnabled=false;
            cfg.AreHostObjectsAllowed=false;
            cfg.IsGeneralAutofillEnabled=false;
            cfg.IsPasswordAutosaveEnabled=false;
            cfg.IsZoomControlEnabled=false;
            cfg.IsSwipeNavigationEnabled=false;
            web.AllowExternalDrop=true;
            w.NewWindowRequested+=(o,a)=>a.Handled=true;
            w.PermissionRequested+=(o,a)=>a.State=CoreWebView2PermissionState.Deny;
            w.DownloadStarting+=(o,a)=>a.Cancel=true;
            w.NavigationStarting+=(o,a)=>{if(authorized || (a.Uri!="about:blank"&&!a.Uri.StartsWith("data:text/html",StringComparison.OrdinalIgnoreCase)))a.Cancel=true;};
            w.AddWebResourceRequestedFilter("*",CoreWebView2WebResourceContext.All);
            w.WebResourceRequested+=(o,a)=>{
                if(!a.Request.Uri.StartsWith("data:",StringComparison.OrdinalIgnoreCase) && a.Request.Uri!="about:blank")
                    a.Response=env.CreateWebResourceResponse(null,403,"Forbidden","");
            };
            w.WebMessageReceived+=Receive;
            w.ProcessFailed+=(o,a)=>{if(!closing&&a.ProcessFailedKind==CoreWebView2ProcessFailedKind.BrowserProcessExited)Fatal("显示组件退出，请重启应用。");};
            string html=File.ReadAllText(Path.Combine(home,"app","index.html"),Encoding.UTF8)
                .Replace("/*APP_JS*/",File.ReadAllText(Path.Combine(home,"app","ui.js"),Encoding.UTF8));
            web.NavigateToString(html);
        } catch(Exception ex){ Fatal("界面启动失败。请确认已完整解压且系统已安装 Microsoft Edge WebView2 运行时。\n"+ex.Message); }
    }
    void Fatal(string msg){
#if TEST
        Console.WriteLine(msg);Environment.ExitCode=2;
#else
        MessageBox.Show(this,msg,Text,MessageBoxButtons.OK,MessageBoxIcon.Error);
#endif
        busy=false;Close();
    }
    void OnThread(Action action) {
        if(IsDisposed||closing||!IsHandleCreated)return;
        try {BeginInvoke(action);}catch(InvalidOperationException){}
    }
    void StartEngine(){
        if(engine!=null)return;
        var info=new ProcessStartInfo(Path.Combine(home,"runtime","python.exe"),
                "-I -B \""+Path.Combine(home,"app","main.py")+"\" \""+stop+"\"") {
            CreateNoWindow=true,UseShellExecute=false,WorkingDirectory=home,
            RedirectStandardInput=true,RedirectStandardOutput=true,RedirectStandardError=true,
            StandardOutputEncoding=Encoding.UTF8,StandardErrorEncoding=Encoding.UTF8
        };
        var p=engine=new Process{StartInfo=info,EnableRaisingEvents=true};
        p.OutputDataReceived+=(s,a)=>{if(a.Data!=null) OnThread(()=>Forward(a.Data));};
        p.ErrorDataReceived+=(s,a)=>{};
        p.Exited+=(s,a)=>OnThread(()=>{if(!closing)Fatal("文档引擎已退出。请完整解压程序，检查运行库后重试。");});
        p.Start();
        p.BeginOutputReadLine();p.BeginErrorReadLine();
    }
    void Forward(string line) {
        if(closing||line.Length==0)return;
        try {
            var msg=json.Deserialize<Msg>(line);
            string ev=(string)msg["event"];
            if(ev=="chooseOutput"){
                var d=SelectDir("原位置无法写入，请选择副本存放位置");
                if(d==null){busy=false;Post(new { @event="resume" });}
                else Write(new {cmd="clean",dest=d});
                return;
            }
            if(ev=="done"||ev=="scanned"){
                output=(string)msg["output"];selectedCopy=null;
                backup=msg.ContainsKey("backup")?(string)msg["backup"]:null;
                var rows=msg["rows"] as System.Collections.IList;
                if(ev=="done"&&rows!=null&&rows.Count==1){
                    var row=rows[0] as Msg;
                    if(row!=null&&row.ContainsKey("dest"))selectedCopy=(string)row["dest"];
                }
            }
            if(ev!="progress")busy=false;
            web.CoreWebView2.PostWebMessageAsJson(line);
#if TEST
            if(ev!="ready")Console.WriteLine(line);else Console.WriteLine("Ready");
            Smoke(ev);
#endif
        }catch(Exception ex){Error(ex.Message);}
    }
    void Write(object obj){
        var bytes=Encoding.UTF8.GetBytes(json.Serialize(obj)+"\n");
        var stream=engine.StandardInput.BaseStream;
        stream.Write(bytes,0,bytes.Length);stream.Flush();
    }
    void Post(object message){web.CoreWebView2.PostWebMessageAsJson(json.Serialize(message));}
    void Error(string message){busy=false;Post(new { @event="error",message=message });}
    void Receive(object sender,CoreWebView2WebMessageReceivedEventArgs e){
        try {
            var req=json.Deserialize<Msg>(e.WebMessageAsJson);
            string cmd=(string)req["cmd"];
            if(cmd=="ready"){
                if(!authorized){authorized=true;StartEngine();}
                return;
            }
            if(!authorized||closing)return;
            if(cmd=="cancel"){if(busy)File.WriteAllText(stop,"1");return;}
            if(busy)return;
            string[] dropped=null;
            if(cmd=="drop"){
                dropped=e.AdditionalObjects.OfType<CoreWebView2File>().Select(f=>f.Path).Where(p=>!String.IsNullOrWhiteSpace(p)).ToArray();
            }
            // Defer native dialogs until WebView2 has returned from its event callback.
            bool includeDevices = req.ContainsKey("includeDevices") && Object.Equals(req["includeDevices"], true);
            OnThread(()=>Dispatch(cmd,dropped,includeDevices));
        }catch(Exception ex){Error(ex.Message);}
    }
    void Dispatch(string cmd,string[] dropped,bool includeDevices){
        try{
            if(closing||busy)return;
            switch(cmd) {
            case "one":
            case "many":
            case "drop":
                if(cmd=="one"){
#if TEST
                    paths=new[]{Environment.GetCommandLineArgs()[1]};
#else
                    using(var pick=new OpenFileDialog{Title="选择要检查的标书",Multiselect=true,CheckFileExists=true,RestoreDirectory=true,
                      Filter="支持的文档|*.docx;*.xlsx;*.pdf;*.doc;*.xls;*.docm;*.xlsm|Word 文档|*.docx;*.doc;*.docm|Excel 工作簿|*.xlsx;*.xls;*.xlsm|PDF 文件|*.pdf"}){
                        if(pick.ShowDialog(this)!=DialogResult.OK)return;
                        paths=pick.FileNames;
                    }
#endif
                }else if(cmd=="many"){
                    var folder=SelectDir("选择标书文件夹");
                    if(folder==null)return;
                    paths=new[]{folder};
                }else if(cmd=="drop")paths=dropped;
                if(paths==null||paths.Length==0)throw new Exception("未能读取拖入的路径，请使用“选择文件”。");
                BeginWork();
                Write(new {cmd="scan",paths=paths});break;
            case "devices":busy=true;Write(new {cmd="devices",includeDevices=includeDevices});break;
            case "clean":BeginWork();Write(new {cmd="clean"});break;
            case "report":
                using(var picker=new SaveFileDialog{Title="保存报告（含完整原值，请勿随标书提交）",DefaultExt="html",Filter="HTML 报告|*.html",
                    RestoreDirectory=true,FileName="标小净_内部检查报告_"+DateTime.Now.ToString("yyyyMMdd_HHmmss")+".html"}){
                    if(picker.ShowDialog(this)!=DialogResult.OK)return;
                    if(File.Exists(picker.FileName))throw new IOException("不会覆盖已有报告，请使用新文件名。");
                    Write(new {cmd="report",path=picker.FileName});
                }break;
            case "backup":
                if(String.IsNullOrEmpty(backup)||!Directory.Exists(backup))
                    throw new IOException("原件备份目录不可用，请在复检详情中核对保存位置。");
                Process.Start(new ProcessStartInfo(Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Windows),"explorer.exe"),"\""+backup+"\""){UseShellExecute=false});
                break;
            case "output":
                if(!String.IsNullOrEmpty(output)&&Directory.Exists(output))
                    Process.Start(new ProcessStartInfo(Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Windows),"explorer.exe"),File.Exists(selectedCopy)?"/select,\""+selectedCopy+"\"":"\""+output+"\""){UseShellExecute=false});
                else Error("没有找到结果文件夹，可能已移动。");
                break;
            case "reset":output=null;backup=null;paths=null;Write(new {cmd="reset"});break;
            }
        }catch(Exception ex){Error(ex.Message);}
    }
    void BeginWork(){
        if(File.Exists(stop))File.Delete(stop);
        busy=true;
        Post(new { @event="progress",title="正在读取文件",detail="仅在本机处理",file="",index=0,total=0 });
    }
    string SelectDir(string title){
        return NativeFolder.Pick(Handle,title);
    }
    void OnClose(object sender,FormClosingEventArgs e){
        if(closing)return;
        if(busy&&e.CloseReason==CloseReason.UserClosing&&
            MessageBox.Show(this,"停止当前检查并退出？已完成的副本将保留。",Text,MessageBoxButtons.YesNo,MessageBoxIcon.Question)!=DialogResult.Yes){e.Cancel=true;return;}
        closing=true;
        try{
            if(engine!=null&&!engine.HasExited){
                File.WriteAllText(stop,"1");Write(new {cmd="quit"});
                if(!engine.WaitForExit(4000))engine.Kill();
            }
        }catch{}
        web.Dispose();
    }
    public void Cleanup(){
        for(int i=0;i<12&&Directory.Exists(temp);i++){
            try{
                string parent=Path.GetFullPath(Path.GetTempPath()).TrimEnd('\\');
                if(String.Equals(Path.GetDirectoryName(Path.GetFullPath(temp)),parent,StringComparison.OrdinalIgnoreCase)
                    && Path.GetFileName(temp).StartsWith("BP-") && (File.GetAttributes(temp)&FileAttributes.ReparsePoint)==0)
                    Directory.Delete(temp,true);
                break;
            }catch{Thread.Sleep(150);}
        }
    }
#if TEST
    async void Smoke(string ev){
        if(ev=="progress")return;
        await System.Threading.Tasks.Task.Delay(400);
        var w=web.CoreWebView2;
        if(ev=="scanned"||ev=="done"){
            for(int i=0;i<40 && await w.ExecuteScriptAsync("!!document.querySelector('.audit')")=="true";i++)
                await System.Threading.Tasks.Task.Delay(100);
        }
        var title=await w.ExecuteScriptAsync("document.querySelector('h1,h2')?.textContent");
        Console.WriteLine("UI "+title);
        if(ev=="ready")await w.ExecuteScriptAsync("document.querySelector('[data-action=one]').click()");
        else if(ev=="scanned" && Environment.GetCommandLineArgs().Contains("--test-device-choice")){
            if(await w.ExecuteScriptAsync("document.querySelector('#device-choice')?.checked")!="false"){
                Environment.ExitCode=3;busy=false;Close();return;
            }
            await w.ExecuteScriptAsync("document.querySelector('#device-choice').click()");
        }
        else if(ev=="scanned"||ev=="selection"){
            if(ev=="selection" && await w.ExecuteScriptAsync("document.querySelector('#device-choice')?.checked")!="true"){
                Environment.ExitCode=4;busy=false;Close();return;
            }
            await w.ExecuteScriptAsync("document.querySelector('[data-action=go]').click()");
        }
        else if(ev=="done"||ev=="error"){Environment.ExitCode=title.Contains("复检通过")?0:1;busy=false;Close();}
    }
#endif
    [DllImport("user32.dll")]static extern bool SetProcessDPIAware();
    [STAThread]
    static void Main(){
        SetProcessDPIAware();
        Application.EnableVisualStyles();Application.SetCompatibleTextRenderingDefault(false);
        using(var win=new Window()){
            try{Application.Run(win);}finally{win.Cleanup();}
        }
    }
}
