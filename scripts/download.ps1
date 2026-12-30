param([string]$Agent)

$ErrorActionPreference = 'Stop'
$repo = 'Error2148/douyin-renovation-editor'
$name = 'douyin-renovation-editor-win64.zip'
$temp = $null
$code = 1

function Invoke-GitHub {
    # Windows PowerShell 5.1 会将重定向的进度提示也当作错误，按 gh 退出码判断。
    $ErrorActionPreference = 'Continue'
    & $gh @args 2>$null
    if ($LASTEXITCODE -ne 0) { throw 'gh' }
}

try {
    $message = '未找到 GitHub CLI（gh）。'
    $gh = (Get-Command gh.exe -CommandType Application).Source
    $message = '无法读取最新发布信息，请检查 gh 登录状态和网络。'
    $json = Invoke-GitHub api --hostname github.com "repos/$repo/releases/latest"
    $release = ($json -join "`n") | ConvertFrom-Json
    $tag = $release.tag_name
    if (-not $tag) { throw 'tag' }

    $message = '最新发布缺少 Windows 完整包或有效的 SHA256 校验值。'
    $assets = @($release.assets | Where-Object { $_.name -ceq $name })
    if ($assets.Count -ne 1 -or $assets[0].digest -notmatch '^sha256:[0-9a-f]{64}$') { throw 'asset' }
    $expected = $assets[0].digest.Substring(7)

    $message = '无法创建私有临时目录。'
    $acl = [Security.AccessControl.DirectorySecurity]::new()
    $acl.SetAccessRuleProtection($true, $false)
    $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new(
        [Security.Principal.WindowsIdentity]::GetCurrent().User,
        'FullControl', 'ContainerInherit, ObjectInherit', 'None', 'Allow'))
    $path = Join-Path ([IO.Path]::GetTempPath()) ([Guid]::NewGuid().ToString('N'))
    $temp = [IO.Directory]::CreateDirectory($path, $acl)
    $zip = Join-Path $temp.FullName $name

    $message = '下载完整包失败，请检查 gh 版本、仓库权限和网络。'
    Write-Host "正在下载 $tag 的 Windows 完整包，下载后将自动校验 SHA-256。"
    Invoke-GitHub release download --repo "github.com/$repo" --pattern $name --dir $temp.FullName '--' $tag
    $message = '完整包 SHA256 校验失败，已停止安装。'
    if ((Get-FileHash -LiteralPath $zip -Algorithm SHA256).Hash -ne $expected) { throw 'digest' }

    $message = '完整包解压失败，请检查文件完整性和磁盘空间。'
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $out = Join-Path $temp.FullName 'unpacked'
    [IO.Compression.ZipFile]::ExtractToDirectory($zip, $out, [Text.Encoding]::UTF8)
    $root = Join-Path $out 'douyin-renovation-editor'
    $python = Join-Path $root 'runtime\python.exe'
    $installer = Join-Path $root 'scripts\install.py'
    $message = '最新发布包缺少 scripts/install.py，请使用 v3.3 或更高版本。'
    if (-not [IO.File]::Exists($installer)) { throw 'installer' }
    $message = '发布包不完整，缺少 runtime/python.exe。'
    if (-not [IO.File]::Exists($python)) { throw 'runtime' }

    $message = '无法启动完整包中的安装程序。'
    $installArgs = @('-B', '-X', 'utf8', $installer)
    if ($Agent) { $installArgs += $Agent }
    & $python @installArgs
    $code = $LASTEXITCODE
} catch {
    [Console]::Error.WriteLine("$message 也可直接下载 https://github.com/$repo/releases/latest/download/$name ，全部解压后运行一键安装.cmd，无需 gh。")
} finally {
    if ($temp) {
        try {
            Remove-Item -LiteralPath $temp.FullName -Recurse -Force
        } catch {
            [Console]::Error.WriteLine('未能清理安装临时目录。')
            if ($code -eq 0) { $code = 1 }
        }
    }
}
exit $code
