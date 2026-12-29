"""
Lançador agendado no Windows de verdade (`scripts/run_local_scheduled.bat`).

Ao ligar o PC, as três tarefas RAC_Local_* disparam no mesmo segundo. O `>>` do
cmd abre o log sem compartilhar escrita: quem chegava em 2º morria com exit 1 e
sem rastro — em 29/12/2026 a noite (fora da janela) ficou com o log e a manhã
não coletou.
"""
import os
import shutil
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(os.name != "nt", reason="exige cmd.exe")

_RAIZ = Path(__file__).resolve().parent.parent

# O estágio B de mentira devolve um exit diferente por slot.
_ESTAGIO_B = (
    "@echo off\r\n"
    "echo inicio %1\r\n"
    "ping -n 4 127.0.0.1 >nul\r\n"
    "echo fim %1\r\n"
    'if "%1"=="manha" exit /b 3\r\n'
    "exit /b 0\r\n"
)


def test_logs_sem_escrita_falha_na_hora(tmp_path):
    scripts = tmp_path / "Eder Teste" / "scripts"
    scripts.mkdir(parents=True)
    lancador = scripts / "run_local_scheduled.bat"
    shutil.copy(_RAIZ / "scripts" / "run_local_scheduled.bat", lancador)
    (scripts.parent / "logs").write_text("um arquivo no lugar da pasta")
    r = subprocess.run(f'"{lancador}" manha', capture_output=True, timeout=20)
    assert r.returncode == 1, r.stdout


def test_tres_turnos_no_mesmo_segundo_rodam_um_por_vez(tmp_path):
    scripts = tmp_path / "Eder Teste" / "scripts"  # espaço no caminho, como no PC
    scripts.mkdir(parents=True)
    lancador = scripts / "run_local_scheduled.bat"
    shutil.copy(_RAIZ / "scripts" / "run_local_scheduled.bat", lancador)
    (scripts / "local_scheduled_collect.bat").write_bytes(_ESTAGIO_B.encode())

    env = {**os.environ, "RAC_NO_SELFUPDATE": "1", "RAC_ESPERA_LOG_S": "1"}
    procs = {
        slot: subprocess.Popen(
            f'"{lancador}" {slot}', env=env, shell=False,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        )
        for slot in ("noite", "manha", "tarde")
    }
    saidas = {s: p.communicate(timeout=90)[0] for s, p in procs.items()}
    codigos = {s: p.returncode for s, p in procs.items()}
    log = (scripts.parent / "logs" / "scheduler.log").read_text(errors="replace")

    assert codigos == {"noite": 0, "manha": 3, "tarde": 0}, (saidas, log)
    marcas = [l.strip() for l in log.splitlines() if l.startswith(("inicio", "fim"))]
    assert len(marcas) == 6, log
    # Um por vez: todo "inicio X" é seguido do "fim X" (o Chrome é um só).
    assert all(
        marcas[i].split()[1] == marcas[i + 1].split()[1] for i in range(0, 6, 2)
    ), log
