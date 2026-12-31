# Retorno do PC coletor depois de dias desligado

Roteiro escrito na parada de 17–28/12/2026. Vale para qualquer parada longa.

## O que acontece quando o PC some

| O que para | O que continua | Consequência |
|---|---|---|
| Oferta/posição (ML, Magalu, Shopee, Casas Bahia, Google, Leroy, dealers) | Amazon e PriceTrack (Actions) | Buraco sem recuperação: SERP de ontem não existe mais |
| Estágio C (`seller_offer_daily`) | Escrita da Amazon em `coletas` | `seller_app` congela no último dia |
| Estágio D (poda) | Import do PriceTrack (~18 MB/dia com índice) | Banco passa da cota (640 MB em 28/12, contra 500 MB) |

Desde Dez/2026 `manutencao_banco.yml` (10:23 BRT) assume os estágios C e D quando
falta SUCCESS do fato ou da poda de ontem para cá.

## Antes do primeiro turno

1. **Banco.** Actions → *Manutenção do Banco (reserva)* → Run workflow. Faz o fato
   do seller e só depois a poda. `DELETE` não encolhe o arquivo da tabela, e
   `VACUUM` comum só devolve páginas vazias do fim dela: com o
   workflow verde e nenhuma coleta rodando, devolva o disco no SQL Editor do
   Supabase, um comando por vez (trava a tabela enquanto roda):

   ```sql
   VACUUM FULL pricetrack_daily;
   ```

   ```sql
   VACUUM FULL coletas;
   ```

   ```sql
   SELECT pg_size_pretty(pg_database_size(current_database()));
   ```

2. **Código e dependências** no PC: `scripts\sync_windows.bat`.
3. **Mercado Livre.** A sessão expirou no turno da manhã de 16/12/2026 (~850
   linhas/turno contra ~5.000). Relogar:
   `python scripts\setup_local_profile.py --site mercadolivre`. Com `ML_EMAIL` e
   `ML_PASSWORD` no `.env` a próxima expiração se resolve sozinha (salvo 2FA ou
   verificação de dispositivo, que são manuais).
4. **Outras sessões:** `python scripts\setup_local_profile.py --site todos --check`.
5. **Tarefas:** `scripts\check_local_scheduler.ps1`.
6. **Amazon no horário (opcional).** `RAC_GH_PAT` no `.env`: token *fine-grained*
   só deste repositório, permissão *Actions: Read and write*. Sem ele a Amazon vem
   pelo cron do Actions, que atrasou 4,7–21,4h na "Abertura" em dezembro.

## O que conferir no primeiro dia

- O `detail` da batida (`pipeline_heartbeat`): ML perto de 40/40 kw e `sessão: logada`.
- Leroy e dealers da manhã gravados como `Abertura` mesmo depois das 12h.
- `seller_offer_daily` com Amazon de 17/12 em diante.
- `local_bestsellers` com batida após a manhã (dia útil).
- `PULADOS HOJE: N dealers` no `detail` da tarde e da noite: já resolvidos de manhã — com dado, ou crônicos
  tentados sem linha (1×/dia). Os nomes estão no log.

## Ressalva sobre o histórico de 09/11 a 16/12/2026

O turno era lido do relógio linha a linha. Nos runs que passaram da fronteira
(71 de 84 entre 09/11 e 06/12) o que foi lido depois dela — em geral Leroy e
dealers — saiu com o turno seguinte, e o da noite após a meia-noite com o **dia**
seguinte. As linhas antigas não foram corrigidas: nesse período, não compare
turnos de Leroy e dealers.
