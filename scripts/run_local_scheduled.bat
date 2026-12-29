@echo off
:: -----------------------------------------------------------------------------
:: run_local_scheduled.bat - Launcher agendado da coleta local (estagio A).
::
:: E o alvo DIRETO das tarefas RAC_Local_* do Task Scheduler - sem "cmd /c" e
:: sem redirect na Action da tarefa. Com espacos no caminho do projeto
:: (C:\Users\Eder Rabelo\...), o cmd.exe descarta a primeira e a ultima aspas
:: do /c e o comando vira "C:\Users\Eder ..." -> a tarefa morria na hora, SEM
:: escrever nada no log. Era a causa de a coleta agendada de Magalu/Shopee/
:: Casas Bahia "nao rodar" (a tarefa do ML, registrada com o .bat direto,
:: nunca teve esse problema). O log agora e feito AQUI dentro.
::
:: Este arquivo deve ficar ESTAVEL (evitar mudancas): o git pull daqui de
:: dentro reescreve os proprios .bat do repo, e o cmd.exe le o arquivo em
:: execucao por offset de bytes - trocar este arquivo durante a execucao
:: corrompe o parse. Duas defesas:
::   1. o bloco entre parenteses abaixo e parseado INTEIRO antes de executar
::      qualquer coisa (sobrevive ao proprio git pull);
::   2. toda logica que evolui (janela de turno, marcador diario, alerta) mora
::      em local_scheduled_collect.bat, que so e lido DEPOIS do pull - sempre
::      na versao mais nova.
::
:: Uso (as tarefas passam so o slot):
::   scripts\run_local_scheduled.bat manha
::   scripts\run_local_scheduled.bat noite
:: Compat legado: scripts\run_local_scheduled.bat 2 alta media
:: Pular o git pull (debug/offline): defina RAC_NO_SELFUPDATE=1
:: Log: logs\scheduler.log
:: -----------------------------------------------------------------------------

setlocal

:: Raiz do projeto = pasta pai deste script
for %%I in ("%~dp0..") do set "BASE_DIR=%%~fI"
cd /d "%BASE_DIR%"
if not exist logs mkdir logs

:: git nao pode pedir credencial em sessao agendada (travaria ate o timeout)
set "GIT_TERMINAL_PROMPT=0"

echo [run_local_scheduled] logando em "%BASE_DIR%\logs\scheduler.log"

:: Um turno por vez: o >> tranca o log, e quem chegava em 2o morria com exit 1
:: sem rastro (29/12/2026: ao ligar o PC os tres turnos disparam juntos, a noite
:: ficou com o log e a manha nao coletou). Agora quem encontra o log ocupado
:: espera a vez, ate 5h (900 x 20s, a duracao maxima de um turno) - o Chrome e
:: um so, entao e mesmo para enfileirar. A janela do turno e conferida DEPOIS da
:: espera. O limite da tarefa (10h) cobre fila + coleta. Desistencia vai para
:: logs\scheduler_fila.log. Segundos entre tentativas: RAC_ESPERA_LOG_S.
:: Pasta sem escrita nao e fila: falha na hora.
set "PROVA=logs\.escrita_%~1"
del "%PROVA%" >nul 2>&1
(echo ok> "%PROVA%") 2>nul
if exist "%PROVA%" goto :log_ok
echo [run_local_scheduled] ERRO: sem escrita em "%BASE_DIR%\logs"
exit /b 1
:log_ok
del "%PROVA%" >nul 2>&1
if not defined RAC_ESPERA_LOG_S set "RAC_ESPERA_LOG_S=20"
set /a PINGS=RAC_ESPERA_LOG_S+1

:: Bloco unico: parseado por completo antes do pull rodar (nao usar :: aqui
:: dentro - comentario :: quebra o parse de blocos entre parenteses).
:: O exit so chega ao Task Scheduler com "exit /b N" explicito como ULTIMO comando
:: do bloco; "exit /b" sozinho entregava 0 (sucesso) numa coleta que falhou. O
:: bloco de fora mantem tudo parseado antes do git pull.
setlocal enabledelayedexpansion
set "RC="
(
for /l %%N in (1,1,900) do if not defined RC (
(
    echo [!DATE! !TIME!] [agendado] === inicio: args=%* ===
    if "%RAC_NO_SELFUPDATE%"=="1" (
        echo [!DATE! !TIME!] [agendado] self-update pulado [RAC_NO_SELFUPDATE=1]
    ) else (
        echo [!DATE! !TIME!] [agendado] git pull --ff-only origin main
        git pull --ff-only origin main
        if errorlevel 1 echo [!DATE! !TIME!] [agendado] AVISO: git pull falhou - seguindo com codigo local
    )
    if exist "%~dp0local_scheduled_collect.bat" (
        call "%~dp0local_scheduled_collect.bat" %*
        set "RC=!ERRORLEVEL!"
    ) else (
        echo [!DATE! !TIME!] [agendado] ERRO: local_scheduled_collect.bat nao encontrado - rode scripts\sync_windows.bat
        set "RC=1"
    )
) >> "%BASE_DIR%\logs\scheduler.log" 2>&1
if not defined RC ping -n %PINGS% 127.0.0.1 >nul
)
if not defined RC (
    echo [!DATE! !TIME!] [%*] desisti: scheduler.log ocupado ou sem permissao por 5h>> "%BASE_DIR%\logs\scheduler_fila.log"
    set "RC=1"
)
exit /b !RC!
)
