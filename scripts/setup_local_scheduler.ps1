# =============================================================================
# setup_local_scheduler.ps1 - Agenda a coleta LOCAL autenticada no notebook.
#
# Desde Set/2026 o PC e o coletor UNICO de oferta/posicao. Cada coleta roda
# TODAS as plataformas (ML + Amazon + Magalu + Casas Bahia + Google Shopping +
# Leroy + Shopee + dealers) com o Chrome real logado (perfil dedicado
# data\chrome_profile), IP residencial, SEM CDP e SEM porta de debug.
#
# Cria 3 tarefas - TRES turnos por dia (mais cobertura que os 2 antigos):
#   1. RAC_Local_Manha   - 08:00 diario + catch-up no logon (janela 8-11h)   -> turno Abertura
#   2. RAC_Local_Tarde   - 14:00 diario + catch-up no logon (janela 12-17h)  -> turno Tarde
#   3. RAC_Local_Noite   - 20:00 diario + catch-up no logon (janela 18-23h)  -> turno Fechamento
#
# Mais Vendidos (RAC_Bestsellers) foi DESCONTINUADO em Set/2026 - foco 100% na
# coleta de oferta/posicao. Este setup remove a tarefa antiga se ela existir.
#
# A ACTION das tarefas e o proprio run_local_scheduled.bat, com argumento so
# "manha"/"tarde"/"noite" - SEM "cmd.exe /c" e SEM redirect ">> log". Motivo (causa
# raiz das coletas agendadas que "nao rodavam"): com 4 aspas + ">>" o cmd.exe
# descarta a primeira e a ultima aspas do /c; como o caminho do projeto tem
# espaco (C:\Users\Eder Rabelo\...), o comando virava "C:\Users\Eder ..." e a
# tarefa morria na hora, sem escrever log. A tarefa do ML (install_tasks.bat)
# sempre funcionou porque usa o .bat direto com log interno - este setup agora
# segue o mesmo padrao (o log e feito dentro do .bat, em logs\scheduler.log).
#
# O run_local_scheduled.bat faz `git pull` e SO ENTAO roda a coleta (via
# local_scheduled_collect.bat) - o notebook sempre coleta com o codigo mais
# novo, sem depender de sync_windows.bat manual. O estagio B tambem chama
# scripts\ensure_deps.bat, que instala o requirements.txt quando ele muda ou
# quando algum pacote critico nao importa: antes disso o codigo era atualizado
# mas a venv nao, e libs novas (ex.: as do Google Drive) simplesmente faltavam. O gatilho de logon cobre o
# notebook desligado/deslogado no horario: ao logar, a tarefa dispara e o
# local_scheduled_collect.bat decide (janela de turno + marcador diario) se
# ainda cabe coletar - sem duplicar e sem gravar turno errado.
#
# Remove as tarefas antigas que dependiam do Chrome CDP / perfil copiado
# (RAC_Autenticada_*, RAC_Chrome_CDP_Startup, RAC_Magalu_*) para nao duplicar.
#
# PRE-REQUISITO (uma vez): faca login na Shopee no perfil dedicado:
#   python scripts\setup_local_profile.py
#
# Uso (PowerShell como Admin):
#   PowerShell -ExecutionPolicy Bypass -File scripts\setup_local_scheduler.ps1
# Remover:
#   PowerShell -ExecutionPolicy Bypass -File scripts\setup_local_scheduler.ps1 -Remove
# Diagnostico (sem admin):
#   PowerShell -ExecutionPolicy Bypass -File scripts\check_local_scheduler.ps1
# =============================================================================

param(
    [switch]$Remove,
    # Usuario Windows dono das tarefas. Preenchido automaticamente no hop de
    # elevacao (ver abaixo) para preservar o usuario INTERATIVO original -
    # se a UAC usar credenciais de outro admin, $env:USERNAME apos a elevacao
    # seria o admin, e as tarefas rodariam na sessao errada (Chrome nao abriria).
    [string]$TaskUser = ""
)

$ErrorActionPreference = "Stop"

# Pausa so quando ha console interativo - evita travar/erro em execucao
# agendada/nao-interativa (a tarefa que chama este script nao tem teclado).
function Wait-Key {
    if ([Environment]::UserInteractive -and $Host.Name -eq "ConsoleHost") {
        Write-Host "Pressione qualquer tecla para fechar..." -ForegroundColor DarkGray
        $null = $Host.UI.RawUI.ReadKey("NoEcho,IncludeKeyDown")
    }
}

# --- Auto-elevacao para Admin -----------------------------------------------
$currentUser = [Security.Principal.WindowsIdentity]::GetCurrent()
$principal   = [Security.Principal.WindowsPrincipal]$currentUser
$isAdmin     = $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)

if (-not $isAdmin) {
    Write-Host "Precisa de Administrador. Re-executando via UAC..." -ForegroundColor Yellow
    # Captura o usuario interativo ATUAL e repassa pro processo elevado, para
    # nao depender do $env:USERNAME de dentro da elevacao (que pode diferir).
    # Nome vindo do token (DOMINIO\usuario como o Windows o resolve), nao de
    # $env:USERDOMAIN - ver Resolve-RacTaskUser abaixo.
    $origUser = $currentUser.Name
    $argList = @(
        "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "`"$PSCommandPath`"",
        "-TaskUser", "`"$origUser`""
    )
    if ($Remove) { $argList += "-Remove" }
    try {
        # -PassThru + exit code do filho: sem isto o pai sempre sai 0 e mascara
        # falhas do setup elevado.
        $proc = Start-Process -FilePath "powershell.exe" -ArgumentList $argList `
            -Verb RunAs -PassThru -Wait
        exit $proc.ExitCode
    } catch {
        Write-Host "ERRO: elevacao UAC negada." -ForegroundColor Red
        exit 1
    }
}

# Raiz do projeto = pasta pai deste script
$BaseDir = Split-Path -Parent $PSScriptRoot
# Wrapper agendado: faz `git pull` e SO ENTAO chama collect_local_authenticated.bat.
# As tarefas nao passam por sync_windows.bat, entao sem esse pull o .bat em disco
# fica defasado (um fix mergeado na vespera so valeria apos sync manual - foi o que
# fez Magalu/Shopee/Casas Bahia nao coletarem numa manha com o .bat ainda quebrado).
$CollectScript = Join-Path $BaseDir "scripts\run_local_scheduled.bat"

# Usa o usuario interativo repassado na elevacao; se rodou ja como admin sem o
# parametro, cai no usuario atual.
if ([string]::IsNullOrWhiteSpace($TaskUser)) {
    $TaskUser = $currentUser.Name
}

# O Task Scheduler resolve -UserId para um SID; um nome que nao resolve falha
# com HRESULT 0x80070534 ("Nao foi feito mapeamento entre os nomes de conta e
# as identificacoes de seguranca"). Foi o que aconteceu em Out/2026 com
# $env:USERDOMAIN = "WORKGROUP" (nome do grupo de trabalho, nao da maquina):
# "WORKGROUP\eder rabelo" nao existe. Valida ANTES de registrar e, se nao
# resolver, cai no nome do token do processo (sempre resolvivel) e depois em
# COMPUTERNAME\usuario.
function Resolve-RacTaskUser([string]$Name) {
    $candidatos = @($Name, $currentUser.Name, "$env:COMPUTERNAME\$env:USERNAME", $env:USERNAME)
    foreach ($c in $candidatos) {
        if ([string]::IsNullOrWhiteSpace($c)) { continue }
        try {
            $sid = (New-Object Security.Principal.NTAccount($c)).Translate([Security.Principal.SecurityIdentifier])
            if ($c -ne $Name) {
                Write-Host "  Usuario '$Name' nao resolve para um SID - usando '$c'" -ForegroundColor Yellow
            }
            return $c
        } catch { }
    }
    throw "Nenhum nome de usuario resolve para um SID (tentei: $($candidatos -join ', ')). Rode de novo com -TaskUser 'MAQUINA\usuario'."
}
$TaskUser = Resolve-RacTaskUser $TaskUser
Write-Host "Usuario das tarefas: $TaskUser" -ForegroundColor Gray

$Tasks       = @("RAC_Local_Manha", "RAC_Local_Tarde", "RAC_Local_Noite")
# Tarefas antigas substituidas/descontinuadas por esta versao. RAC_Bestsellers
# entra aqui: Mais Vendidos saiu da coleta em Set/2026, entao re-rodar o setup
# limpa a tarefa antiga em vez de deixa-la disparando uma coleta que sumiu.
$LegacyTasks = @(
    "RAC_Autenticada_Manha", "RAC_Autenticada_Noite", "RAC_Chrome_CDP_Startup",
    "RAC_Magalu_Manha", "RAC_Magalu_Noite", "RAC_Bestsellers"
)

if ($Remove) {
    foreach ($t in $Tasks) {
        if (Get-ScheduledTask -TaskName $t -ErrorAction SilentlyContinue) {
            Unregister-ScheduledTask -TaskName $t -Confirm:$false
            Write-Host "  Removida: $t" -ForegroundColor Yellow
        }
    }
    Write-Host "Tarefas removidas." -ForegroundColor Green
    Wait-Key
    exit 0
}

if (-not (Test-Path $CollectScript)) {
    Write-Error "Script nao encontrado: $CollectScript"
    exit 1
}
# Estagio B (logica de janela/marcador) - precisa existir no disco tambem
$StageB = Join-Path $BaseDir "scripts\local_scheduled_collect.bat"
if (-not (Test-Path $StageB)) {
    Write-Error "Script nao encontrado: $StageB - rode scripts\sync_windows.bat (ou git pull) antes."
    exit 1
}

New-Item -ItemType Directory -Force -Path (Join-Path $BaseDir "logs") | Out-Null

# Remove tarefas legadas
foreach ($t in $LegacyTasks) {
    if (Get-ScheduledTask -TaskName $t -ErrorAction SilentlyContinue) {
        Unregister-ScheduledTask -TaskName $t -Confirm:$false
        Write-Host "  Substituida (removida): $t" -ForegroundColor Yellow
    }
}

# Roda como o usuario logado, sem elevacao (Chrome precisa da sessao de UI).
$taskPrincipal = New-ScheduledTaskPrincipal -UserId $TaskUser -LogonType Interactive -RunLevel Limited

# ACTION = o proprio .bat, com aspas embutidas (mesmo formato da tarefa do ML,
# que nunca falhou). NUNCA voltar para "cmd.exe /c ... >> log": com espacos no
# caminho o cmd.exe descarta aspas e a tarefa morre sem log (ver cabecalho).
# Paginas/prioridade ficam no local_scheduled_collect.bat - a Action so leva o
# slot, entao ajustes futuros chegam via git pull sem re-registrar a tarefa.
function New-RacAction([string]$Slot) {
    New-ScheduledTaskAction -Execute "`"$CollectScript`"" -Argument $Slot `
        -WorkingDirectory $BaseDir
}

# Gatilho de catch-up: ao logar no Windows, a tarefa dispara (com 2 min de
# folga pra rede/Wi-Fi subir) e o estagio B decide se ainda cabe coletar
# (janela do turno + marcador diario). Cobre notebook desligado/deslogado
# no horario agendado - principal buraco do agendamento fixo.
function New-RacLogonTrigger {
    $t = New-ScheduledTaskTrigger -AtLogOn -User $TaskUser
    $t.Delay = "PT2M"
    return $t
}

# WakeToRun: acorda o notebook em suspensao no horario (senao a coleta so rodaria
# quando alguem usasse a maquina). StartWhenAvailable: se a hora foi perdida
# (desligado), roda assim que possivel. RestartCount/Interval: retenta se a
# execucao falhar (ex.: pull/coleta com erro transiente). IgnoreNew: os gatilhos
# de horario e de logon podem coincidir - nao empilha instancias.
# Limite de 10h = ate 5h na fila do lancador (run_local_scheduled.bat) + 5h de
# coleta (era 5h ate Dez/2026 e 4h ate Out/2026). O Task Scheduler MATA a tarefa
# no limite - e o processo morto nao chega ao estagio C (materializacao do
# seller_app). Em 14/10/2026 a coleta da manha terminou com SUCESSO em 4h04min
# (ML lento sob bloqueio antibot) e foi encerrada antes de materializar: o
# Track Position Seller ficou sem o dia inteiro. A repescagem do ML no fim do
# turno (RAC_RETRY_COOLDOWN_MIN, padrao 30 min) tambem alonga o run. Nos
# horarios normais (8/14/20h) os turnos nao se sobrepoem (coleta de ate 5h) e,
# se um atrasar, o seguinte espera na fila. check_local_scheduler.ps1 avisa se o registro ainda for o antigo.
$TaskTimeLimitHours = 10
$AllPlatforms = "ML+Amazon+Magalu+CB+GoogleShopping+Leroy+Shopee+dealers"

Write-Host "Registrando: RAC_Local_Manha (08:00 diario + catch-up no logon)" -ForegroundColor Cyan
$triggers = @((New-ScheduledTaskTrigger -Daily -At "8:00AM"), (New-RacLogonTrigger))
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -StartWhenAvailable -WakeToRun -RestartCount 2 -RestartInterval (New-TimeSpan -Minutes 10) `
    -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Hours $TaskTimeLimitHours)
Register-ScheduledTask -TaskName "RAC_Local_Manha" `
    -Action (New-RacAction "manha") -Trigger $triggers -Settings $settings -Principal $taskPrincipal `
    -Description "Coleta local autenticada ($AllPlatforms) - turno Abertura, janela 8-11h" `
    -Force | Out-Null

Write-Host "Registrando: RAC_Local_Tarde (14:00 diario + catch-up no logon)" -ForegroundColor Cyan
$triggers = @((New-ScheduledTaskTrigger -Daily -At "2:00PM"), (New-RacLogonTrigger))
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -StartWhenAvailable -WakeToRun -RestartCount 2 -RestartInterval (New-TimeSpan -Minutes 10) `
    -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Hours $TaskTimeLimitHours)
Register-ScheduledTask -TaskName "RAC_Local_Tarde" `
    -Action (New-RacAction "tarde") -Trigger $triggers -Settings $settings -Principal $taskPrincipal `
    -Description "Coleta local autenticada ($AllPlatforms) - turno Tarde, janela 12-17h" `
    -Force | Out-Null

Write-Host "Registrando: RAC_Local_Noite (20:00 diario + catch-up no logon)" -ForegroundColor Cyan
$triggers = @((New-ScheduledTaskTrigger -Daily -At "8:00PM"), (New-RacLogonTrigger))
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -StartWhenAvailable -WakeToRun -RestartCount 2 -RestartInterval (New-TimeSpan -Minutes 10) `
    -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Hours $TaskTimeLimitHours)
Register-ScheduledTask -TaskName "RAC_Local_Noite" `
    -Action (New-RacAction "noite") -Trigger $triggers -Settings $settings -Principal $taskPrincipal `
    -Description "Coleta local autenticada ($AllPlatforms) - turno Fechamento, janela 18-23h" `
    -Force | Out-Null

Write-Host ""
Write-Host "===========================================================" -ForegroundColor Green
Write-Host "  Tarefas registradas!" -ForegroundColor Green
Write-Host "===========================================================" -ForegroundColor Green
Write-Host "Testar:      Start-ScheduledTask -TaskName 'RAC_Local_Manha'" -ForegroundColor Gray
Write-Host "Logs:        Get-Content '$BaseDir\logs\scheduler.log' -Tail 50" -ForegroundColor Gray
Write-Host "Diagnostico: PowerShell -ExecutionPolicy Bypass -File scripts\check_local_scheduler.ps1" -ForegroundColor Gray
Write-Host ""
Write-Host "IMPORTANTE:" -ForegroundColor Yellow
Write-Host "  1. Faca login na Shopee 1x: python scripts\setup_local_profile.py" -ForegroundColor Yellow
Write-Host "  1b. Drive (destino do historico e dos CSVs) - sem isto o dado fica" -ForegroundColor Yellow
Write-Host "      so nesta maquina: python scripts\gdrive_setup.py --check" -ForegroundColor Yellow
Write-Host "  1c. Chave do Supabase: use a service_role. Com a chave anon o" -ForegroundColor Yellow
Write-Host "      teto de tempo cai para 3s (etapas da automacao ADMIN falham" -ForegroundColor Yellow
Write-Host "      com 57014) e a tabela bestsellers, que tem RLS, recusa a" -ForegroundColor Yellow
Write-Host "      escrita. A coleta agora diz no log qual chave esta em uso." -ForegroundColor Yellow
Write-Host "  2. O notebook precisa estar LIGADO e com voce logado no Windows" -ForegroundColor Yellow
Write-Host "     nos horarios (o Chrome abre na sua sessao de UI). Se estiver" -ForegroundColor Yellow
Write-Host "     desligado, a coleta roda no proximo LOGON dentro da janela" -ForegroundColor Yellow
Write-Host "     (manha 8-11h / tarde 12-17h / noite 18-23h)." -ForegroundColor Yellow
Write-Host ""
Wait-Key
