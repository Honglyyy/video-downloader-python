' Silent Windows launcher for MediaDrop (no black console window)
Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")

scriptDir = fso.GetParentFolderName(WScript.ScriptFullName)
projectDir = fso.GetParentFolderName(scriptDir)
venvPythonw = projectDir & "\.venv\Scripts\pythonw.exe"

If fso.FileExists(venvPythonw) Then
    shell.CurrentDirectory = projectDir
    shell.Run """" & venvPythonw & """ """ & projectDir & "\desktop_app.py""", 0, False
Else
    ' First run: run launch_windows.bat visibly so user sees dependency setup progress
    shell.Run "cmd /c """ & scriptDir & "\launch_windows.bat""", 1, False
End If
