import subprocess, pathlib
d = pathlib.Path("sonda dir"); d.mkdir()
(d/"b.bat").write_bytes(b'@echo off\r\nif "%1"=="m" exit /b 3\r\nexit /b 0\r\n')
H = '@echo off\nsetlocal enabledelayedexpansion\nset "RC="\n'
V = {
 "plano": 'call "%~dp0b.bat" m\nexit /b\n',
 "bloco_original": '(\ncall "%~dp0b.bat" %*\nexit /b\n) >> "%~dp0l.txt" 2>&1\n',
 "bloco_rc": '(\ncall "%~dp0b.bat" %*\nset "RC=!ERRORLEVEL!"\necho rc=!RC!\nexit /b !RC!\n)\n',
 "for_rc_bloco": '(\nfor /l %%N in (1,1,3) do if not defined RC (\n(\ncall "%~dp0b.bat" %*\nset "RC=!ERRORLEVEL!"\n) >> "%~dp0l.txt" 2>&1\n)\necho rc=!RC!\nif defined RC exit /b !RC!\nexit /b 1\n)\n',
 "for_rc_cmdexit": '(\nfor /l %%N in (1,1,3) do if not defined RC (\n(\ncall "%~dp0b.bat" %*\nset "RC=!ERRORLEVEL!"\n) >> "%~dp0l.txt" 2>&1\n)\necho rc=!RC!\ncmd /c exit !RC!\n)\n',
 "for_rc_exit": '(\nfor /l %%N in (1,1,3) do if not defined RC (\n(\ncall "%~dp0b.bat" %*\nset "RC=!ERRORLEVEL!"\n) >> "%~dp0l.txt" 2>&1\n)\necho rc=!RC!\nexit !RC!\n)\n',
 "for_rc_fora": 'for /l %%N in (1,1,3) do if not defined RC (\n(\ncall "%~dp0b.bat" %*\nset "RC=!ERRORLEVEL!"\n) >> "%~dp0l.txt" 2>&1\n)\necho rc=!RC!\nexit /b %RC%\n',
}
for n, c in V.items():
    f = d/f"{n}.bat"; f.write_bytes((H+c).replace("\n","\r\n").encode())
    a = subprocess.run(f'"{f.resolve()}" m', capture_output=True, text=True)
    b = subprocess.run(f'cmd.exe /c call "{f.resolve()}" m', capture_output=True, text=True)
    print("SONDA", n, "direto", a.returncode, "call", b.returncode, a.stdout.strip(), a.stderr.strip()[:80])
