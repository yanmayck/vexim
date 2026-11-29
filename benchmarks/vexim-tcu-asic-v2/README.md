# Vexim TCU v2

A v2 usa 256 PEs INT8 com acumulação local INT32. A cada ciclo de cálculo, o
array recebe 16 ativações e 16 pesos. A distribuição tem registradores por
linha e coluna, e os 256 PEs processam o mesmo índice K simultaneamente. Cada
PE retém seu acumulador até o último K do tile. A quantização lê uma cópia
desse resultado enquanto o próximo tile começa. O DMA grava 16 vetores INT8
de 16 bytes por tile de saída.

Dois pares de bancos de 64 KiB dão 256 KiB de SRAM. Cada par mantém um painel
de ativações e um de pesos. Um painel de entrada alimenta vários tiles de
saída antes da próxima carga. O DMA pode preencher o outro par enquanto os
PEs calculam. Cada banco registra a saída de leitura antes do mux que escolhe
o par. O epílogo replica o multiplicador de escala assinado em quatro grupos
com capturas em ciclos distintos, quatro canais por grupo.

## Interface

O host preenche os 16 vieses com `config_valid` enquanto o acelerador está
livre, configura escala e shift e pulsa `begin_job`. Escala, shift e viés
valem para o job inteiro. Cada descritor é aceito com
`panel_valid && panel_ready`. Um descritor rejeitado sinaliza `panel_error`
no handshake e pode ser reenviado corrigido. São aceitos K de 16 a 4096,
dimensões de 1 a 63 tiles por eixo e até 4096 beats por operando. M e N são
formados por tiles de 16. O host preenche bordas quando necessário.

- Um beat tem 16 bytes. `panel_src` e `panel_dst` são endereços em beats de
  24 bits. O host mantém as regiões dentro desse espaço.
- A leitura do painel envia primeiro A, ordenado por tile de M e por K. Em
  seguida envia B, ordenado por tile de N e por K. A resposta do DMA vem na
  ordem dos pedidos. Os dois tamanhos em beats são `panel_rows * panel_k` e
  `panel_cols * panel_k`.
- A saída segue a ordem tile M, tile N, linha interna. O descritor final tem
  `panel_last=1`; `done` indica que o último beat de saída foi aceito.
- A PMU contabiliza ciclos úteis com os 256 PEs válidos, ciclos restantes do
  pipeline e ciclos sem MAC útil esperando o painel ou o DMA de escrita. A
  soma das três categorias iguala o total. Os contadores de bytes registram
  apenas transferências aceitas.

## Verilator e Roofline

As três cargas passaram com 344.064 saídas iguais à referência escalar.
Também passaram dois casos de canto com escala negativa, um acesso até o
fim do banco com K=4096 e um GEMM com K=512. São 361.472 saídas verificadas
por configuração. A convolução roda
como GEMM 1024 × 64 × 576 com `im2col` no host. Os contadores incluem os
bytes desse `im2col` lidos pelo DMA. O custo de gerar o `im2col` no host fica
fora da simulação.

| Carga | Ciclos v1 | Ciclos v2 | MACs úteis v2 | Bytes DMA v2 | Teto HBM a 3,35 TB/s |
|---|---:|---:|---:|---:|---:|
| MLP 128 × 128 × 128 | 40.510 | 10.041 | 81,59% | 65.536 | 214,40 TOPS |
| QKV 512 × 512 × 64 | 323.647 | 67.392 | 97,25% | 458.752 | 245,03 TOPS |
| Conv3×3 1024 × 64 × 576 | 728.127 | 154.914 | 95,19% | 1.024.000 | 246,99 TOPS |

A ocupação é `2*M*N*K / (512*ciclos)`. O teto Roofline multiplica a
intensidade aritmética observada pelo orçamento de banda HBM3 compartilhada.
O v1 já retinha os parciais internamente em RAM de saída. A redução do
tráfego externo vem de carregar A/B por painel e reutilizá-los em vários
tiles. A eliminação da reinstalação de pesos e do dreno a cada K=16 remove
ciclos improdutivos. A potência da H100 é o TDP de placa de 700 W e o pico
denso de 1.979 TOPS resulta em 2,827 TOPS/W de pico/TDP. A potência do tile
no OpenROAD é estimada por Liberty/RCX, sem o PHY, a HBM e o restante da placa.

## ASAP7 após roteamento

| Métrica | Resultado |
|---|---:|
| Frequência na varredura com setup e hold atendidos | 933,9 MHz |
| Potência estimada nesse ponto | 130,2 mW |
| Pico INT8 | 0,478 TOPS |
| Eficiência de pico do tile | 3,67 TOPS/W |
| Área do die | 0,253 mm² |
| Área de células e macros, excluindo fillers | 0,129 mm² |
| Violações reportadas pelo roteador detalhado | 0 |

A STA usa os parasitas extraídos e o corner descrito no relatório. O
netlist final preserva 32 flip-flops `scale_group`, oito para cada grupo.
O caminho de setup mais longo vai de `received[7]`, no controle DMA,
até `addr_in[6]` da macro `sram_a1.ram_1`. O OpenSTA ainda reporta
817 violações de transição máxima. O GDS inclui
as células padrão e o roteamento até as posições de oito macros de SRAM
preditivas. A geometria interna delas requer uma vista GDS que o PDK
distribuído não fornece. A checagem independente no KLayout fica registrada
separadamente no relatório de execução.

## Reprodução

Rode da raiz do repositório. O Docker de simulação reutiliza a imagem do v1.

```bash
docker build -t vexim-tcu-h100 -f benchmarks/vexim-tcu-h100/Dockerfile .
bench=benchmarks/vexim-tcu-asic-v2
build=build/vexim-tcu-asic-v2
docker run --rm --user "$(id -u):$(id -g)" -v "$PWD:/repo" -w /repo \
  vexim-tcu-h100 python3 "$bench/run.py" "$build"
```

O fluxo físico usa OpenROAD Flow Scripts (ORFS). As referências para as
bibliotecas são ORFS `8ba54e723175036fbe1a3541c7a1141cfc4f83b9` e
OpenRAM/Sky130 `965df150c754fe2b3f93a0bd1f9883eb114279b2`.

```bash
orfs=/workspace/asic-orfs
openram=/workspace/asic-sky130-sram
git clone https://github.com/The-OpenROAD-Project/OpenROAD-flow-scripts.git "$orfs"
git -C "$orfs" checkout 8ba54e723175036fbe1a3541c7a1141cfc4f83b9
git clone https://github.com/VLSIDA/sky130_sram_macros.git "$openram"
git -C "$openram" checkout 965df150c754fe2b3f93a0bd1f9883eb114279b2
export ORFS_IMAGE=openroad/orfs@sha256:581c019dc97bfd0a5fe3f71cfbf3f6781c9922c48e0c2e6c341a1c178ec1ef43
docker pull "$ORFS_IMAGE"

for pdk in asap7 sky130hd; do
  python3 "$bench/asic-flow/configure.py" "$pdk" "$build/vexim_tcu_v2.sv" \
    "$build/$pdk" --orfs "$orfs" --openram "$openram"
  "$bench/asic-flow/run-docker.sh" "$orfs" "$build/$pdk/config.mk" finish
  "$bench/asic-flow/run-docker.sh" "$orfs" "$build/$pdk/config.mk" drc
done
"$bench/asic-flow/run-docker.sh" "$orfs" "$build/sky130hd/config.mk" lvs
python3 "$bench/benchmark_vs_h100.py" "$build"
```

Se o driver Docker VFS esgotar o armazenamento ao extrair a imagem
completa, use o contêiner compacto. A extração verifica o SHA-256 da camada
do ORFS que contém OpenROAD e Yosys. Defina as duas variáveis antes de
executar os mesmos alvos do fluxo.

```bash
docker build -t vexim-orfs-slim -f "$bench/asic-flow/Dockerfile.slim" "$bench/asic-flow"
export ORFS_TOOLS=$(python3 "$bench/asic-flow/fetch-tools.py" "$PWD/$build/tools")
export ORFS_IMAGE=vexim-orfs-slim
```

Com `6_final.spef` disponível, o script opcional repete a STA em vários
períodos para incluir o efeito dos caminhos de meio ciclo das SRAMs.

```bash
"$bench/asic-flow/run-docker.sh" "$orfs" "$build/sky130hd/config.mk" run \
  RUN_SCRIPT="$PWD/$bench/asic-flow/sweep.tcl" RUN_LOG_NAME_STEM=tcu-sweep
```

Durante uma rota longa, a auditoria abaixo lê o último banco OpenDB
concluído. O relatório distingue as contagens desse checkpoint dos números
obtidos após a extração de parasitas.

```bash
"$bench/asic-flow/run-docker.sh" "$orfs" "$build/sky130hd/config.mk" run \
  RUN_SCRIPT="$PWD/$bench/asic-flow/audit-checkpoint.tcl" RUN_LOG_NAME_STEM=tcu-checkpoint
python3 "$bench/benchmark_vs_h100.py" "$build"
```

O floorplan alternativo do Sky130 agrupa os macros por banco em um die
de 10 × 8 mm. Ele usa CUGR na rota global e mantém os arquivos em
`FLOW_VARIANT=wide`.

```bash
"$bench/asic-flow/run-docker.sh" "$orfs" "$build/sky130hd/config.mk" finish \
  FLOW_VARIANT=wide DIE_AREA='0 0 10000 8000' CORE_AREA='25 25 9975 7975' \
  PRE_DETAIL_ROUTE_TCL="$PWD/$bench/asic-flow/detail-route-checkpoint.tcl" \
  MACRO_PLACEMENT_TCL="$PWD/$bench/asic-flow/sky130-wide-macros.tcl" GLOBAL_ROUTE_USE_CUGR=1
```

Para gravar o checkpoint global antes de executar o roteamento detalhado,
rode primeiro o alvo `grt` até o Make retornar. Depois execute `finish`
com as mesmas variáveis. Em uma máquina com memória limitada, isso
permite executar o roteamento detalhado dos dois PDKs em sequência.
O hook `PRE_DETAIL_ROUTE_TCL` grava pares ODB/SDC em `wide/checkpoints/`
para as passagens completas com a menor contagem de violações do
TritonRoute até aquele ponto. Esses arquivos preservam a rota anterior se
a sessão cair durante um reroteamento de antena. As checagens de antena
e de GDS mantêm seus resultados próprios.

Para retomar de um desses pares, copie-o para `orfs/results/sky130hd/`
`vexim_tcu_v2/resume-source/` com os nomes `5_1_grt.odb` e `5_1_grt.sdc`.
Execute `route` com `FLOW_VARIANT=resume` e
`FLOW_INPUT_VARIANT=resume-source`, mantendo os parâmetros do floorplan
de origem. Em seguida execute `finish` com `FLOW_VARIANT=resume`.

O arquivo `asic-flow/klayout-low-memory.py` carrega o deck do PDK com
dois workers no DRC e um no LVS. Passe seu caminho absoluto em
`KLAYOUT_DRC_FILE` e, no Sky130, em `KLAYOUT_LVS_FILE` para reduzir o
paralelismo das checagens.

O ASAP7 usa oito `fakeram_2048x128` com LEF e Liberty preditivos. A
hierarquia do GDS deixa os oito núcleos SRAM abstratos, pois o ORFS não
fornece a sua geometria interna. O Sky130 usa 128 instâncias OpenRAM
`32×512` com LEF, Liberty, GDS e CDL. O script de relatório usa a contagem
do DEF e expande os mestres CDL do Sky130 para contar dispositivos MOS do
esquemático. A potência usa a atividade vectorless do OpenSTA. O cálculo de
TOPS/W usa o clock da análise de potência quando o mesmo ponto passa em
setup e hold.

Referências — [NVIDIA H100](https://www.nvidia.com/en-us/data-center/h100/),
[ORFS](https://github.com/The-OpenROAD-Project/OpenROAD-flow-scripts),
[macros OpenRAM para Sky130](https://github.com/VLSIDA/sky130_sram_macros).
