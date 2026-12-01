# Vexim-TCU v4.2 para Edge AI

A v4.2 parte de `f45ca31`. A definição Verilog do PE INT4/E8M0 é idêntica à da v4.1. A revisão troca a alimentação do array e o escalonamento da acumulação e do DMA.

## Perfil RTL do GEMM 1024³

Os contadores classificam ciclos de cada tile. Em cada execução, a soma das quatro classes é exatamente quatro vezes os ciclos da malha. `compute_active` conta ciclos de emissão do array, inclusive uma janela em que o clock gating pode congelar uma linha zerada. `dma_load_stall` conta a espera exposta por operandos. `drain_stall` inclui o escoamento do pipeline e o fold dos parciais quando bloqueiam a emissão. `ctrl_overhead` inclui preparação de escala, limpeza e sincronização. O teste usa o mesmo padrão determinístico de lacunas de entrada nas duas revisões. Os dois modos calculam o mesmo GEMM com pesos previamente estruturados em 2:4. O caminho denso armazena e processa seus zeros.

| Revisão e modo | Ciclos da malha | Computação | Espera por carga | Dreno e fold | Controle |
|---|---:|---:|---:|---:|---:|
| v4.1 denso | 3.808.256 | 13,77% | 16,46% | 64,55% | 5,23% |
| v4.1 2:4 | 3.546.112 | 7,39% | 17,67% | 69,32% | 5,62% |
| v4.2 denso | 613.705 | **85,43%** | 1,55% | 1,67% | 11,35% |
| v4.2 2:4 | 350.537 | **74,78%** | 2,42% | 2,93% | 19,87% |

O maior bloqueio da v4.1 era o fold serial em SRAM. A v4.2 captura os parciais na fronteira do bloco E8M0 e processa quatro colunas por ciclo enquanto os PEs recebem os próximos pares. Em 2:4 há uma janela de quatro emissões e um ciclo de separação entre blocos, que também busca as escalas. O par de slots de resultado permite drenar uma saída enquanto o tile calcula o próximo frame. No 1024³ esparso, o RTL registrou 246.543 ciclos de malha com DMA e computação simultâneos e 13.299 com dreno e computação simultâneos.

Os dois slots de entrada têm SRAMs fisicamente separadas. Cada banco lógico é dividido em duas faixas de endereço par e ímpar. O tile aceita dois beats de 128 bits de A e dois de B por ciclo, totalizando 64 bytes por ciclo na entrada local. O multicast registrado distribui os mesmos beats aos dois consumidores da linha ou coluna da malha. São 16 macros `fakeram_512x128`, com 128 KiB físicos por tile. A v4.1 usava quatro macros de 32 KiB cada. A acumulação INT32 e os slots de saída da v4.2 usam registradores.

Os 1.048.576 resultados de cada modo coincidiram com a v4.1 e com a referência inteira do compilador. Em dois passes INT8, o MLP reteve **348 de 360 acertos (96,67%)** e os **3.600 logits** coincidiram com o ONNX. QKV e FFN passaram no teste do Transformer. Um teste 64×64×16 com longos bloqueios na saída conferiu outros 4.096 resultados bit a bit. [Resultados Verilator e SHA-256 dos resultados](evidence/v42-benchmark.json)

Com outliers de 30×, o MSE caiu de 35,84 com INT4 convencional para 10,29 com INT4/E8M0 denso. A similaridade cosseno subiu de 0,9529 para 0,9866. A poda 2:4 nesse mesmo teste aumentou o MSE para 73,62, com cosseno 0,8997. Os modos denso e esparso coincidem bit a bit com suas referências quantizadas correspondentes.

## Tiling e tráfego externo

`vexim-nn --v42` emite `VXM5`. `PREFETCH` descreve o painel empacotado, `DMA_LOAD_ASYNC` inicia a carga de um frame 32×32 em um dos dois slots locais, `BARRIER` verifica a conclusão da carga desse slot e `EXEC` lança o frame. Cada frame ocupa quatro tiles 16×16. O compilador usa painéis 256×256 até K=1.024 e 128×128 acima desse limite, com 288 KiB de capacidade em cada slot L2. A malha e os slots locais rodam em RTL. O harness interpreta as instruções e modela os dois slots L2, com prefetch do próximo painel e taxa de reposição de 32 bytes por ciclo. O contador LPDDR5 representa a fronteira externa desse modelo.

| 1024³ | Leitura v4.1 | Leitura v4.2 | Escrita INT32 | Tráfego total v4.2 |
|---|---:|---:|---:|---:|
| Denso | 36 MiB | 4,5 MiB | 4 MiB | **8,5 MiB** |
| 2:4 | 32 MiB | 4 MiB | 4 MiB | **8 MiB** |

O ganho vem do reuso oito vezes maior na fronteira LPDDR5. O DMA local continua consumindo 36 MiB de entradas densas ou 32 MiB esparsas. A projeção de placa cobra esse tráfego no dimensionamento da interface do L2. A distribuição na malha de 32 ou 64 tiles permanece uma projeção.

## Medição física e Roofline da v4.2

O tile passou pela rota global em ASAP7 com 374.995 células padrão, 16 macros de SRAM e die de **0,1827 mm²**, 23,4% maior que o da v4.1. A rota global terminou com zero excesso de capacidade, pico agregado de 5,82 GiB e Fmax estimado de 758,60 MHz. O TritonRoute gravou um checkpoint com GDS e SPEF após a extração RC. O processo de rota detalhada teve pico agregado de **7,39 GiB** e deixou 35 marcações, incluindo 28 curtos, seis violações de espaçamento metálico e uma de espaçamento de fim de linha. Os hashes do GDS, DEF e SPEF estão na evidência. [Medições físicas e projeção](evidence/v42-physical.json)

Com o SPEF, o Fmax estimado com todas as portas no SDC foi de **679,58 MHz**. A 1,35 ns, o OpenSTA encontrou 25 violações de setup, zero de hold, 92 de transição e três de capacitância. As piores folgas foram −121,50 ps de setup e +16,79 ps de hold. O pior caminho parte de `rst` e termina em `row_enable[3]`. Em uma análise que exclui apenas 19 saídas de diagnóstico, o pior caminho funcional passou de `out_col[1]` a `out_data[428]`, com folga de setup de −72,59 ps e Fmax reportado de **702,94 MHz** no SDC de 1,35 ns. A meta de 740–800 MHz ficou em aberto para este layout. [Comando da análise funcional](physical/timing-functional.tcl)

O diagnóstico independente do KLayout voltou a encontrar uma marcação `GATE.ACTIVE.S.4` dentro da célula de biblioteca `AO211x2_ASAP7_75t_R`, com 5 nm de espaçamento ante o mínimo de 9 nm. O diagnóstico cobre essa regra. As SRAMs do fluxo usam modelos preditivos de LEF e Liberty. [Resultado do diagnóstico](evidence/v42-base-gate-active.lyrdb)

Com os parasitas extraídos e clock de referência de 740,74 MHz, o OpenSTA estima 171,70, **196,37** e 246,12 mW para atividades de 0,05, 0,10 e 0,20 por ciclo, todas com duty de 0,5. A tabela usa 0,10 e escala o consumo dinâmico para o clock de cada cenário. Os ciclos Verilator equivaleriam, no clock de referência, a 0,648 TOPS por tile no GEMM denso ou 1,134 TOPS equivalentes em 2:4. O fechamento de timing ainda limita a operação do tile nessa frequência. A potência segue uma estimativa sem vetores da carga.

O modelo de placa dimensiona dois conjuntos de 36 macros `fakeram7_256x256`, um para leitura e outro para a reposição do próximo painel. As 72 macros fornecem 576 KiB e somam **0,2011 mm²** pelos contornos LEF. O OpenSTA estima **2,128 mW por macro** com a biblioteca de SRAM TT, carga de saída de 1 fF, atividade de 0,10 por ciclo e clock de 740,74 MHz. As macros somam 153,22 mW nesse ponto. A projeção reserva mais 10 mW estáticos e 50 mW dinâmicos para o controlador L2. A área do controlador e da distribuição de dados ainda depende de implementação física.

O modelo escala o clock do tile e do L2 à mesma taxa, mantém o leakage e usa a mesma LPDDR5 de 32 GB/s, 20 pJ/bit e eficiência de regulação de 88% da v4.1. Cobra 0,85 W de base para PHY, LPDDR5, host e NoC/DMA. O teto interno de alimentação é de 864 bytes por ciclo, obtidos com 36 bancos de leitura, 32 bytes por banco e eficiência assumida de 75%. A vazão nominal usa o mínimo entre os ciclos RTL escalados pelo número de grupos, esse teto do L2 e a LPDDR5. Em seguida, a potência determina a redução de clock. A taxa da interface PHY segue o domínio da LPDDR5. [Fórmulas da projeção](physical/project-v42.py)

### GEMM 1024³ no orçamento de 2,45 W

| Configuração | Precisão | Utilização RTL 2×2 | LPDDR5 leitura + escrita | Clock no modelo (MHz) | Potência (W) | TOPS | TOPS/W |
|---|---|---:|---:|---:|---:|---:|---:|
| v4.1, 32 tiles | INT4/E8M0 2:4 | 7,39% | 12 MiB | 191,67 | 2,45 | 0,929 | 0,379 |
| v4.1, 64 tiles | INT4/E8M0 2:4 | 7,39% | 12 MiB | 94,57 | 2,45 | 0,916 | 0,374 |
| v4.2, 32 tiles | INT4/E8M0 denso | 85,43% | 8,5 MiB | 44,76 | 2,45 | 1,253 | 0,511 |
| v4.2, 64 tiles | INT4/E8M0 denso | 85,43% | 8,5 MiB | 23,18 | 2,45 | 1,139 | 0,465 |
| v4.2, 32 tiles | INT4/E8M0 2:4 | 74,78% | 8 MiB | 31,04 | 2,45 | **1,521** | **0,621** |
| v4.2, 64 tiles | INT4/E8M0 2:4 | 74,78% | 8 MiB | 22,32 | 2,45 | 1,234 | 0,504 |
| v4.2 SRAM e repouso, 32 tiles | INT4/E8M0 denso | 83,21% | 8,5 MiB | 58,73 | 2,45 | 1,601 | 0,654 |
| v4.2 SRAM e repouso, 64 tiles | INT4/E8M0 denso | 83,21% | 8,5 MiB | 30,24 | 2,45 | 1,487 | 0,607 |
| v4.2 SRAM e repouso, 32 tiles | INT4/E8M0 2:4 | 71,44% | 8 MiB | 40,51 | 2,45 | **1,897** | **0,774** |
| v4.2 SRAM e repouso, 64 tiles | INT4/E8M0 2:4 | 71,44% | 8 MiB | 29,03 | 2,45 | 1,605 | 0,655 |
| Hailo-10H, referência nominal | INT4 | — | — | — | 2,50 | 40 | 16 |
| Axelera Metis, referência nominal | INT8 | — | — | — | 14,27 implícitos | 214 | 15 |

As linhas v4.1 reproduzem a projeção anterior com 12 MiB de tráfego após reuso idealizado e sem custo de um L2 físico. As linhas v4.2 incluem o L2 estimado acima. As linhas com SRAM usam o último layout com dreno em SRAM e saída registrada, potência estimada de 157,84 mW com extração RC e um modelo de repouso da memória. Os tiles e os contornos das SRAMs L2 somam 6,0475 mm² no conjunto de 32 tiles e 11,8939 mm² no conjunto de 64 tiles, antes da área do controlador L2, NoC, PHY e pads. A utilização da tabela vem da malha 2×2 no Verilator. As placas maiores, seus clocks e sua vazão são projeções. TOPS em 2:4 conta operações densas equivalentes. Os números comerciais são picos nominais de referência. [Evidência da variante SRAM](evidence/v42-registered-io.json) · [Hailo-10H](https://hailo.ai/products/ai-accelerators/hailo-10h-ai-accelerator/) · [Axelera Metis](https://axelera.ai/metis-ai-platform)

O pico esparso a 740,74 MHz seria de 48,55 TOPS em 32 tiles e 97,09 TOPS em 64 tiles. Escalar os ciclos do RTL reduz esses números a 36,30 e 72,61 TOPS. O L2 compartilhado limita os 64 tiles a 40,96 TOPS nesse clock. A LPDDR5 tem teto de 8,192 TOPS para a intensidade medida de 256 operações por byte. No ponto de 2,45 W, o modelo projeta 1,521 TOPS para 32 tiles com 5,94 GB/s de LPDDR5. As cargas nos trilhos são 0,850 W de base, 0,328 W nos tiles, 0,027 W no L2 e 0,951 W em transferências. O total de 2,156 W passa a 2,45 W na entrada com a eficiência de regulação de 88%. A potência limita o clock nas quatro configurações v4.2. Com 64 tiles, o leakage cresce e a banda compartilhada do L2 reduz o ganho de duplicar a computação. Os 32 tiles esparsos melhoram a projeção anterior em **64%** e continuam abaixo das referências comerciais. [Parcelas por configuração e limites do modelo](evidence/v42-physical.json)

### Reprodução do perfil

Os comandos usam a imagem Verilator e as dependências Python da reprodução da v4.1, abaixo.

```bash
bench=benchmarks/vexim-tcu-v4
python3 "$bench/run.py" build/v42-reference --profile --gemm1024
python3 "$bench/run.py" build/v42 --v42 --gemm1024
for mode in mx4 mx4-2:4; do
  cmp "build/v42-reference/gemm1024/$mode/rtl.i32" "build/v42/gemm1024/$mode/rtl.i32"
done
```

### Reprodução física da v4.2

Use o checkout ORFS e a imagem fixados nas instruções da v4.1. Extraia o OpenROAD original da mesma imagem antes de ajustar o tamanho do lote do TritonRoute.

```bash
out=build/v42
python3 "$bench/physical/prepare.py" "$out/asap7" --orfs "$orfs" --v42
tile=$(realpath "$out/asap7/tile")
printf '%s\n' 'set_global_routing_layer_adjustment M2-M7 0.10' > "$tile/grt-capacity.tcl"
"$bench/physical/run.sh" "$orfs" "$tile/config.mk" grt \
  PRE_GLOBAL_ROUTE_TCL="$tile/grt-capacity.tcl" |& tee "$out/tile-grt.log"
cp "$bench/physical/power.tcl" "$tile/"
"$bench/physical/run.sh" "$orfs" "$tile/config.mk" run \
  RUN_SCRIPT="$tile/power.tcl" RUN_LOG_NAME_STEM=power-grt TCU4_POWER_FROM_GRT=1
cp "$bench/physical/l2-"{power.tcl,probe.v} "$tile/"
"$bench/physical/run.sh" "$orfs" "$tile/config.mk" run \
  RUN_SCRIPT="$tile/l2-power.tcl" RUN_LOG_NAME_STEM=l2-power |& tee "$out/l2-power.log"
python3 "$bench/physical/tune-drt-batch.py" "$out/openroad-stock" "$out/openroad-batch16" --batch-size 16
TCU4_PNR_VIRTUAL_KIB=33554432 ORFS_OPENROAD_BIN="$out/openroad-batch16" \
  TCU4_DRT_STOCK=1 TCU4_DRT_THREADS=4 TCU4_DRT_END_ITER=12 \
  "$bench/physical/route.sh" "$orfs" "$tile/config.mk" |& tee "$out/tile-finish.log"
"$bench/physical/audit.sh" "$orfs" "$tile/config.mk" base power
cp "$bench/physical/timing-functional.tcl" "$tile/"
"$bench/physical/run.sh" "$orfs" "$tile/config.mk" run \
  RUN_SCRIPT="$tile/timing-functional.tcl" RUN_LOG_NAME_STEM=timing-functional
python3 "$bench/physical/project-v42.py" "$out" --orfs "$orfs" \
  --baseline "$bench/evidence/v42-benchmark.json"
```

O limite de RSS agregado na rota detalhada é de 9,5 GiB. A primeira tentativa abortou dentro do alocador ao esgotar o espaço virtual de 16 GiB, com pico residente de 6,36 GiB. Com espaço virtual de 32 GiB, o roteador chegou a 35 marcações, ante 164.202 iniciais. A iteração 13 atingiu 9,5 GiB de RSS antes de gravar o checkpoint. O comando acima para na iteração 12 para gerar um arquivo de retomada e permitir a extração RC antes dos reparos locais. A contagem final de DRC depende de novas medições.

Os reparos locais leem `5_2_route.odb` e escrevem em uma nova variante. Em um teste com o checkpoint da v4.1, a retomada preservou a conectividade, manteve zero marcações do TritonRoute e gerou outro GDS e SPEF, com Fmax de 820,01 MHz.

```bash
TCU4_PNR_VIRTUAL_KIB=33554432 ORFS_OPENROAD_BIN="$out/openroad-batch16" \
  TCU4_DRT_RESUME=1 TCU4_ROUTE_WINDOW=1 TCU4_DRT_THREADS=2 \
  "$bench/physical/route.sh" "$orfs" "$tile/config.mk" repair base |& tee "$out/tile-repair.log"
"$bench/physical/audit.sh" "$orfs" "$tile/config.mk" repair power
python3 "$bench/physical/project-v42.py" "$out" --orfs "$orfs" --variant repair \
  --baseline "$bench/evidence/v42-benchmark.json"
```

Na v4.2, a retomada simples chegou a três marcações e foi abortada pela verificação de conectividade em 23 redes. O ECO subsequente libera os fios das redes com marcações ou falha de conectividade, além dos afetados pela mudança de células. Com o SPEF original carregado, `repair_design` reduziu as violações de transição de 92 para 10. `repair_timing` melhorou a pior folga de setup para −8,51 ps antes do novo roteamento. O ECO usa uma variante própria de layout. [Redes selecionadas no checkpoint](evidence/v42-base-target-nets.txt)

As janelas manuais de uma célula acumularam 620.456 marcações aos primeiros 10% do passe inicial e foram interrompidas. A estratégia padrão do TritonRoute detectou 487 redes sem rota no checkpoint misto e usou o modo incremental. Aos 10% do primeiro passe, registrou 783 marcações. O limite de RSS da tentativa de ECO abaixo é de 12 GiB. O fluxo original que gerou o GDS medido continua com limite de 9,5 GiB. `TCU4_DRT_SNAPSHOT_DIR` é opcional e grava um ODB com as marcações após cada iteração enquanto restarem violações.

```bash
cp "$bench/evidence/v42-base-target-nets.txt" "$tile/eco-target-nets.txt"
python3 "$bench/physical/tune-drt-batch.py" "$out/openroad-stock" "$out/openroad-batch8" --batch-size 8
TCU4_PNR_VIRTUAL_KIB=33554432 TCU4_PNR_RSS_KIB=12582912 ORFS_OPENROAD_BIN="$out/openroad-batch8" \
  TCU4_DRT_STOCK=1 TCU4_DRT_END_ITER=12 TCU4_DRT_THREADS=4 TCU4_ECO_TARGET_NETS="$tile/eco-target-nets.txt" \
  "$bench/physical/eco.sh" "$orfs" "$tile/config.mk" base extracted-eco extracted
"$bench/physical/audit.sh" "$orfs" "$tile/config.mk" extracted-eco power
```

A rota incremental do ECO terminou com **seis marcações**, contra 35 no layout original, e verificou a conectividade das redes. O pico agregado foi de **8,39 GiB**. As seis marcações ficaram no mesmo corredor entre duas SRAMs de operandos. Após extração, o Fmax com todas as portas caiu para **651,59 MHz**. A 1,35 ns, o OpenSTA reportou −184,70 ps de setup, +16,99 ps de hold, 22 violações de setup, zero de hold e 62 de transição. A análise das portas funcionais encontrou **717,80 MHz** e folga de −43,14 ps. O OpenSTA estimou **196,38 mW** a 740,74 MHz com atividade de 0,10 e duty de 0,5. O diagnóstico do KLayout repetiu a marcação em `AO211x2_ASAP7_75t_R`. As projeções de placa continuam usando a potência do layout original. [Medições e hashes do ECO](evidence/v42-extracted-eco.json) · [Diagnóstico do KLayout](evidence/v42-extracted-eco-gate-active.lyrdb)

A retomada até a iteração 24 manteve as seis marcações e gravou outro checkpoint conectado. A alteração do floorplan abaixo aborda a geometria desse corredor desde o placement.

## Dreno em SRAM, FFN residente e potência em repouso

### SRAM para resultados prontos

A variante `--sram-drain` mantém o array 16×16 e uma única cópia dos acumuladores INT32 em registradores. Depois do último fold, ela transfere uma coluna por ciclo para duas macros `fakeram7_64x256`. As macros têm 4 KiB físicos, dos quais 2 KiB guardam dois resultados completos. Um registrador de leitura sustenta o protocolo de saída durante bloqueios. As escritas usam a habilitação das macros. A cópia de 16 ciclos pode coincidir com a carga dos operandos do próximo frame.

| GEMM 1024³ | Dreno em registradores | Dreno em SRAM | Utilização com SRAM |
|---|---:|---:|---:|
| INT4/E8M0 denso | 613.705 ciclos | 630.090 ciclos | 83,21% |
| INT4/E8M0 2:4 | 350.537 ciclos | 366.922 ciclos | 71,44% |

As 1.048.576 saídas de cada modo coincidiram com a v4.2. A versão SRAM também passou o teste de bloqueio prolongado da saída, os logits do MLP ONNX e QKV/FFN do Transformer. A recompilação do modo VXM5 padrão reproduziu todos os contadores e saídas da suíte publicada.

| ASAP7 após síntese | Dreno em registradores | Dreno em SRAM | Variação |
|---|---:|---:|---:|
| Células padrão | 326.651 | 276.182 | −15,5% |
| Flip-flops `DFFHQNx1` | 40.273 | 32.598 | −19,1% |
| Macros de SRAM | 16 | 18 | +2 |
| Área mapeada com macros (mm²) | 0,08449 | 0,08154 | −3,5% |
| Potência estimada da netlist (mW) | 106,14 | 98,19 | −7,5% |

O OpenSTA usa o clock ideal de 740,74 MHz, atividade de 0,10 por ciclo e duty de 0,5 para as duas netlists. Os valores incluem os modelos Liberty das macros. A estimativa é anterior à CTS e à extração de parasitas dos fios. [Medições por variante](evidence/v42-edge.json)

### Saída registrada e espaçamento das SRAMs

`--registered-io` insere um estágio elástico na saída de 512 bits e registra as portas de diagnóstico. A saída sustenta um beat por ciclo após o primeiro e mantém o dado enquanto o receptor estiver bloqueado. Com `--sram-drain`, o estágio acrescentou um ciclo a cada execução do GEMM 1024³. O resultado ficou em 630.091 ciclos no modo denso e 366.923 em 2:4. As 1.048.576 saídas por modo mantiveram o mesmo SHA-256, e os testes de bloqueio, MLP ONNX, QKV, FFN e outliers passaram. [Medições no Verilator](evidence/v42-registered-io.json)

A configuração física dessa variante pede 12 µm de canal completo entre macros e exclui `AO211x2_ASAP7*` do mapeamento e dos reparos. O espaçamento visa o corredor com as seis marcações, e a exclusão visa a violação encontrada no GDS da célula de biblioteca. A síntese mapeou **274.054 células padrão** (16,1% abaixo do dreno original em registradores) e 18 macros de SRAM, somando **0,08137 mm² de área mapeada**, sem instâncias `AO211x2_ASAP7*`. Com a mesma anotação de atividade da tabela acima, o OpenSTA estimou **98,54 mW** antes da CTS e da extração dos fios. [Contagem e potência da netlist](evidence/v42-registered-io.json)

O floorplan posicionou as 18 macros com vão mínimo de 11,976 µm após ajuste à grade. A rota global terminou com **321.757 células padrão**, zero excesso de trilhas e pico de **5,13 GiB** de RSS. A STA com parasitas estimados reportou **992,61 MHz** de Fmax, +342,55 ps de setup e +20,00 ps de hold no SDC de 1,35 ns. As contagens de setup, hold, transição e capacitância foram zero nessa etapa. [Métricas da rota global](evidence/v42-registered-io.json)

Com os parasitas estimados da rota global, o OpenSTA calculou 135,68, **156,28** e 197,38 mW para atividades de 0,05, 0,10 e 0,20 por ciclo, com duty de 0,5. Usando a estimativa intermediária e os ciclos do dreno registrado, o modelo de repouso a 2,45 W daria 1,900 TOPS esparsos em 32 tiles e 1,610 em 64. A tabela de placa abaixo usa a potência já extraída do layout original como referência.

A rota detalhada verificou conectividade e exportou GDS, DEF e SPEF. Usou **5,70 GiB** de RSS e deixou **2.557 marcações geométricas**, todas num trecho de aproximadamente 39 × 16 µm perto da entrada no topo. Com o SPEF e todas as portas no SDC, o OpenSTA calculou **892,08 MHz** de Fmax. A 740,74 MHz, as folgas foram **+229,02 ps** para setup e **+19,22 ps** para hold, com zero violações dessas duas classes. A 800 MHz, as folgas foram **+129,02 ps** e **+19,22 ps**. Ainda há 92 violações de transição e duas de capacitância no ponto de 740,74 MHz. [Medições extraídas e hashes dos três arquivos](evidence/v42-registered-io.json)

O KLayout registrou zero itens no teste isolado de `GATE.ACTIVE.S.4` depois da exclusão da célula `AO211x2_ASAP7*`. O relatório do TritonRoute acima continua sendo a referência para as marcações de interconexão. [Diagnóstico da regra de biblioteca](evidence/v42-registered-io-gate-active.lyrdb)

Com atividade de 0,10 por ciclo, duty de 0,5 e clock de 740,74 MHz, a potência `vectorless` pós-rota foi **156,71 mW**. O die de **0,1827 mm²** manteve 321.757 células padrão e 18 macros. A vazão sustentada combina os ciclos por malha de quatro tiles no Verilator com o clock de referência. O modo 2:4 usa operações densas equivalentes.

| GEMM 1024³ por tile | Pico (TOPS) | Sustentado (TOPS) | Sustentado (TOPS/W) | Sustentado (TOPS/mm²) |
|---|---:|---:|---:|---:|
| INT4/E8M0 denso | 0,759 | 0,631 | 4,03 | 3,45 |
| INT4/E8M0 2:4 | 1,517 | 1,084 | 6,92 | 5,93 |

Usando a potência extraída desta variante e o mesmo orçamento de 2,45 W com repouso, o modelo projeta **1,899 TOPS** (0,775 TOPS/W, 40,56 MHz) para 32 tiles e **1,608 TOPS** (0,656 TOPS/W, 29,09 MHz) para 64 tiles no GEMM 2:4. O SwiGLU 2:4 residente fica em **0,872** e **0,832 TOPS**. As medições de timing vêm de STA em ASAP7. Os números de placa dependem dos controladores e da memória modelados abaixo.

```bash
io=build/v42-registered-io
python3 "$bench/run.py" "$io" --v42 --sram-drain --registered-io --gemm1024 --fused-ffn
python3 "$bench/physical/prepare.py" "$io/asap7" --orfs "$orfs" --v42 --sram-drain --registered-io
io_tile=$(realpath "$io/asap7/tile")
printf '%s\n' 'set_global_routing_layer_adjustment M2-M7 0.10' > "$io_tile/grt-capacity.tcl"
"$bench/physical/run.sh" "$orfs" "$io_tile/config.mk" grt PRE_GLOBAL_ROUTE_TCL="$io_tile/grt-capacity.tcl"
TCU4_PNR_VIRTUAL_KIB=33554432 ORFS_OPENROAD_BIN="$out/openroad-batch8" \
  TCU4_DRT_STOCK=1 TCU4_DRT_THREADS=4 TCU4_DRT_END_ITER=12 \
  "$bench/physical/route.sh" "$orfs" "$io_tile/config.mk"
"$bench/physical/audit.sh" "$orfs" "$io_tile/config.mk" base power
```

Na quinta iteração da rota detalhada, as 3.872 marcações estavam concentradas num retângulo de aproximadamente 40 × 14 µm perto dos pinos de entrada no topo. Um teste do posicionador com `-min_distance 0.34` reduziu o máximo de pinos `load_data` em qualquer janela de 20 µm de 196 para 53. O HPWL dos pinos na colocação de teste passou de 76,1 para 101,1 mm. A verificação no OpenDB aplicou 322 mudanças no topo e conferiu as posições de todos os 1.139 pinos de sinal, preservando os demais. É uma medição do posicionamento dos pinos. [Dados e hashes do teste](evidence/v42-registered-io.json)

O ECO que moveu esses pinos depois da primeira rota reduziu as violações extraídas de transição de 92 para 36 e as de capacitância de duas para zero. Setup e hold ficaram positivos até 800 MHz, com Fmax estimado de **893,39 MHz**. A potência foi 156,71 mW no mesmo ponto de 740,74 MHz. A rota incremental verificou conectividade com **6,62 GiB** de RSS. A contagem geométrica subiu de 2.557 para **5.574** no mesmo trecho do die. Um novo placement e CTS com o maior espaçamento produziu uma rota global com zero excesso de trilhas e Fmax estimado de **940,87 MHz**. [Comparação das variantes físicas](evidence/v42-registered-io.json)

O último layout, com pinos espaçados antes do placement, terminou com **zero marcações do TritonRoute** e passou na verificação de conectividade. A rota detalhada levou 2h55min e atingiu **6,93 GiB de RSS**. O GDS e o SPEF desse layout dão **838,28 MHz** de Fmax estimado em STA. A 800 MHz, setup e hold ficaram em **+57,08 ps** e **+18,58 ps**, com zero violações de setup, hold e capacitância. Restam **78 violações de transição**. O die mede 0,1827 mm² e contém 321.724 células padrão e 18 SRAMs preditivas. A potência estimada com 0,10 transição por ciclo e duty de 0,5 foi **157,84 mW** a 740,74 MHz. Esse é o layout de referência das linhas com SRAM na comparação de placa. O diagnóstico isolado da regra `GATE.ACTIVE.S.4` registrou zero itens no KLayout. [Medições, configuração e hashes](evidence/v42-registered-io.json) · [Diagnóstico do KLayout](evidence/v42-final-pin-spacing-gate-active.lyrdb)

```bash
io_design=$(awk '$2 == "DESIGN_NICKNAME" {print $4}' "$io_tile/config.mk")
io_results="$io_tile/orfs/results/asap7/$io_design"
pin_probe="$io_results/pin-spacing-probe"
mkdir -p "$pin_probe"
cp "$io_results/base/3_1_place_gp_skip_io."{odb,sdc} "$pin_probe/"
"$bench/physical/run.sh" "$orfs" "$io_tile/config.mk" do-3_2_place_iop \
  FLOW_VARIANT=pin-spacing-probe PLACE_PINS_ARGS='-min_distance 0.34'
python3 "$bench/physical/plan-top-pin-eco.py" "$io_results/base/3_2_place_iop.tcl" \
  "$pin_probe/3_2_place_iop.tcl" "$io_tile/top-pin-moves.txt"
```

### SwiGLU com intermediários residentes

`vexim-nn ffn-plan 32 256 512` reserva **132,5 KiB** no L2 para a entrada empacotada e dois tensores INT32 intermediários. Os comandos VXM6 de Up e Gate pedem que o dreno escreva nessa reserva. Down lê o produto `Up × SiLU(Gate)` do L2. Os três GEMMs passam pelo RTL e o simulador da residência usa os valores efetivamente produzidos pelo RTL como entrada para o próximo estágio. O L2, a ativação e o requantizador são comportamentais. A simulação cobra 16 posições de epílogo por ciclo e contabiliza 137 KiB de tráfego de epílogo no L2. Os arquivos do harness registram os valores para auditoria.

| Precisão do FFN | Ciclos com spill | Ciclos residente | LPDDR5 com spill | LPDDR5 residente |
|---|---:|---:|---:|---:|
| INT4/E8M0 denso | 19.083 | 14.267 | 540 KiB | 252,5 KiB |
| INT4/E8M0 2:4 | 15.307 | 10.203 | 492 KiB | **204,5 KiB** |

Os dois esquemas produziram as mesmas saídas bit a bit nos dois modos. O cenário com spill grava e relê os dois intermediários e grava o produto empacotado antes de Down. A versão residente traz a entrada uma vez, carrega os pesos e grava a saída final na LPDDR5. Isso reduz o tráfego externo esparso em 58,4%. As 17 macros SRAM adicionais para a reserva somam 0,0475 mm² de contorno LEF e entram na projeção de potência.

### Projeção do controle de potência em 2,45 W

O cenário com repouso mantém 250 mW de host e 50 mW de base para NoC. PHY e LPDDR5 têm orçamentos de 450 mW ativos e 170 mW em repouso. O modelo permite entrar em repouso durante 75% dos intervalos ociosos e calcula a fração de transferência a partir da banda efetivamente usada. Isso reduz a parcela independente de tráfego de 850 para **540 mW**. O restante da potência de PHY e LPDDR5 depende da fração ativa, além dos 20 pJ/bit de transferência. A parcela dinâmica de NoC escala com o clock e com a utilização da porta L2. Esses valores são premissas de placa e incluem uma reserva de atividade durante intervalos curtos.

| Carga 2:4 | Sistema | Clock 32 (MHz) | 32 tiles (TOPS) | 32 tiles (TOPS/W) | Clock 64 (MHz) | 64 tiles (TOPS) | 64 tiles (TOPS/W) |
|---|---|---:|---:|---:|---:|---:|---:|
| GEMM 1024³ | Base fixa | 31,04 | 1,521 | 0,621 | 22,32 | 1,234 | 0,504 |
| GEMM 1024³ | Com repouso | 37,61 | 1,843 | 0,752 | 27,50 | 1,521 | 0,621 |
| SwiGLU 32×256×512, com spill | Base fixa | 24,01 | 0,316 | 0,129 | 11,37 | 0,299 | 0,122 |
| SwiGLU 32×256×512, residente | Base fixa | 34,80 | 0,687 | 0,280 | 16,51 | 0,652 | 0,266 |
| SwiGLU 32×256×512, residente | Com repouso | 42,29 | **0,834** | **0,341** | 20,30 | 0,801 | 0,327 |

A tabela usa a estimativa elétrica com SPEF do tile v4.2 como referência comum. O GEMM usa os ciclos do dreno em registradores, e o SwiGLU usa os ciclos do dreno em SRAM. Os números de placa ainda dependem da implementação dos controladores L2, PHY e NoC. [Resultados da variante SRAM, escalonamento e projeções](evidence/v42-edge.json)

Com 256 operações por byte externo e 20 pJ por bit, só o tráfego do GEMM esparso consumiria 25 W para sustentar 40 TOPS. Mesmo dedicando os 2,156 W dos trilhos à transferência, o teto seria **3,45 TOPS** nessa carga. A residência do SwiGLU reduz o volume que passa por essa interface e melhora a vazão projetada de ponta a ponta.

```bash
edge=build/v42-sram-drain
python3 "$bench/run.py" "$edge" --v42 --sram-drain --gemm1024 --fused-ffn
python3 "$bench/physical/prepare.py" "$edge/asap7" --orfs "$orfs" --v42 --sram-drain
edge_tile=$(realpath "$edge/asap7/tile")
"$bench/physical/run.sh" "$orfs" "$edge_tile/config.mk" synth
for candidate in "$tile" "$edge_tile"; do
  cp "$bench/physical/power-netlist.tcl" "$candidate/"
  "$bench/physical/run.sh" "$orfs" "$candidate/config.mk" run \
    RUN_SCRIPT="$candidate/power-netlist.tcl" RUN_LOG_NAME_STEM=power-netlist
done
python3 "$bench/physical/project-v42.py" "$out" --orfs "$orfs" --edge-build "$edge" \
  --baseline "$bench/evidence/v42-benchmark.json"
```

---

## Relatório de referência da v4.1

A v4.1 parte do commit [7022192](https://github.com/yanmayck/vexim/tree/7022192add4900c7b28d8cfd5ff542ac849d22b8/benchmarks/vexim-tcu-v4). O Verilator confirmou a execução densa e 2:4 de INT4/E8M0 e a equivalência bit a bit do MLP ONNX executado com INT8 decomposto. O benchmark anterior continua auditável em [simulação v4](evidence/simulation.json) e [medições físicas v4](evidence/physical.json).

## Tile e caminho crítico

- Cada PE do array de 16 × 16 tem dois multiplicadores assinados 4 × 4. Os produtos de cada bloco de 16 elementos acumulam em um registrador de 12 bits. Em 2:4, cada grupo de pesos conserva dois valores e dois índices por quatro posições, e o PE combina as ativações correspondentes. O clock gating continua por linha. Cancelar uma ativação de linha congela o registro de produtos, e pesos zero isolam o respectivo operando.
- Registros de linha e coluna separam os dados e seletores da SRAM dos multiplicadores. O controle esparso chega a esses registros, e cada PE recebe a mesma interface nos dois modos. Outro estágio separa os multiplicadores da soma no acumulador.
- O E8M0 usa `2^(E−127)`. Um shifter por linha alinha as somas dos blocos à escala comum de saída com arredondamento para o par mais próximo e saturação INT32. O pipeline separa seleção, shift e saturação. Endereços reservados nos quatro bancos existentes armazenam o total INT32 de cada coluna enquanto o array prepara o próximo bloco. A alternância entre leitura e escrita evita adicionar uma quinta macro de SRAM. A escrita externa continua em INT32.
- O caminho de hardware executa exclusivamente INT4. O formato INT4/E8M0 é experimental. O OCP MX v1.0 documenta MXFP4 e MXINT8. [Especificação OCP MX v1.0](https://www.opencompute.org/documents/ocp-microscaling-formats-mx-v1-0-spec-final-pdf) · [Microsoft microxcaling](https://github.com/microsoft/microxcaling)
- O compilador Rust produz duas submissões densas por trecho de até 1.024 posições em K quando uma camada pede INT8 exato. Ele representa um byte assinado como `16h + l + 8`, com `l = (byte & 15) − 8` e `h = byte >> 4`. A primeira passagem usa o dígito baixo de B e a segunda usa o alto. Em cada passagem a expansão de K combina os dois dígitos de A, com expoente adicional 4 para o dígito alto. O host reconstitui o resultado com `Dlo + 16 Dhi + 8 sum(A) + 8 sum(B) − 64 K`. Assim, cada passagem continua usando os multiplicadores INT4 e os shifts do tile.

## Validação em Verilator

| Carga | Modo | Resultado | Ciclos RTL da malha |
|---|---|---:|---:|
| MLP ONNX, 360 imagens | INT8 em duas passagens | 348/360, 96,67%, todos os 3.600 logits idênticos | 35.712 |
| MLP ONNX, 360 imagens | INT4/E8M0 denso | 337/360, 93,61% | 9.576 |
| MLP ONNX, 360 imagens | INT4/E8M0 2:4 | 321/360, 89,17% | 8.964 |
| MLP ONNX, 360 imagens | Oculta em INT4/E8M0, classificador INT8 decomposto | 345/360, 95,83% | 18.288 |
| Transformer, 36 tokens, seis projeções | INT8 em duas passagens | Saída final idêntica à referência CPU | 31.456 |
| Transformer, 36 tokens, seis projeções | INT4/E8M0 denso | 16.128 valores conferidos bit a bit | 8.368 |
| Transformer, 36 tokens, seis projeções | INT4/E8M0 2:4 | 16.128 valores conferidos bit a bit | 7.832 |
| Outliers de 30×, produto 48 × 48 × 256 | INT4/E8M0 denso | MSE 10,294 e cosseno 0,98659 | — |

Os resultados bit a bit em INT4 usam a referência inteira do compilador para o mesmo formato, escalas e poda. O baseline de outliers em INT4 convencional teve MSE 35,839, cosseno 0,95292. A v4.1 reduziu o MSE em **71,3%**. O INT8 convencional ficou em MSE 0,310. A validação de qualidade usa um MLP treinado e um Transformer sintético. Atenção, LayerNorm, viés e ativação do modelo rodam no host.

No GEMM 64 × 64 × 256 com os mesmos pesos podados, os modos denso e 2:4 produziram saídas idênticas. A malha fez 3.824 e 3.568 ciclos e leu 36.864 e 32.768 bytes, respectivamente. A escrita foi de 16.384 bytes nos dois modos. O INT8 decomposto fez 15.016 ciclos e movimentou 180.224 bytes. Os contadores incluem padding, multicast 2 × 2 e a drenagem do pipeline. [Resultados da simulação v4.1](evidence/v41-simulation.json)

## Resultado físico do tile ASAP7

A meta do fluxo é 1,35 ns, ou 740,74 MHz. A v4 anterior testou 4,4 ns após um caminho de setup estimado em 3,74 ns. A comparação usa o clock e a potência extraída no mesmo ponto. A biblioteca lógica ASAP7 é preditiva e usa RVT, canto FF, 0,77 V e 0 °C. A biblioteca FakeRAM declara 0,70 V e 25 °C. As SRAMs possuem LEF e Liberty e estão representadas por contornos vazios no GDS.

A síntese do tile caiu de 308.079 para 131.857 células padrão, uma redução de 57,2%. A área de lógica mapeada caiu de 0,03509 para 0,01562 mm². Com as quatro macros de SRAM, o total caiu de 0,07941 para 0,05994 mm². A estimativa de área de die do floorplan é 0,1480 mm².

O roteamento global de referência fechou com folgas estimadas de +172,98 ps para setup e +18,76 ps para hold, zero violações estimadas de transição e Fmax estimado de 849,61 MHz. O pico agregado amostrado nessa etapa foi 3,01 GiB. O checkpoint ainda usa parasitas de rota global.

Os lotes com 1.024 janelas esgotaram o limite preventivo de RAM na rota detalhada mesmo com janelas de três ou duas células. A rodada seguinte usou a estratégia de roteamento padrão com lotes de 32. O utilitário `tune-drt-batch.py` verifica a assinatura do executável original e aplica a alteração de `RouterConfiguration::BATCHSIZE` em uma cópia. As regras e os verificadores permanecem ativos.

### Primeira rota detalhada

O TritonRoute convergiu de 47.766 para **zero violações de rota** em 1h06min. O processo OpenROAD chegou a 6,42 GiB de RSS e o pico agregado amostrado do fluxo foi **6,44 GiB**. O fluxo exportou o GDSII com 156.460 células padrão e quatro macros de SRAM e extraiu o SPEF. Com o clock propagado e os parasitas extraídos, o OpenSTA mediu **+130,35 ps de setup** e **+25,53 ps de hold** a 1,35 ns. O Fmax estimado foi **819,90 MHz**. A rechecagem a **800 MHz**, com atrasos de E/S de 125 ps, deu +40,35 ps de setup e +15,53 ps de hold. A primeira rota deixou 13 violações de transição, com pior folga de −102,68 ps para um limite de 320 ps.

O consumo de referência da primeira rota foi estimado em 51,07 mW a 740,74 MHz. [Medições da primeira rota](evidence/v41-physical.json)

### Reparo pós-rota e auditoria independente

O primeiro `repair_design` com o SPEF de referência inseriu 38 buffers. `repair_timing` confirmou setup e hold antes da nova rota. O segundo TritonRoute zerou as marcações de rota em 34min e teve pico de processo de 6,72 GiB. Com o novo SPEF, o OpenSTA confirmou setup de +130,30 ps e hold de +25,77 ps. As violações de transição subiram de 13 para 28, com potência estimada de 51,07 mW a 0,10 transição por ciclo. [Medições do reparo automático](evidence/v41-eco-physical.json)

O primeiro reparo dirigido dividiu as quatro redes que concentravam as 13 violações. A comparação estrutural das netlists reproduziu as conexões das 137.334 instâncias originais após colapsar os quatro buffers não inversores adicionados. O TritonRoute zerou as marcações em 22min23s com pico agregado de **4,27 GiB**. O novo SPEF deu Fmax estimado de **820,07 MHz** e, a 800 MHz, setup de **+40,59 ps** e hold de **+15,80 ps**. Restou uma transição de 320,03 ps no pino `_197034_/A2`, em uma rede com dez cargas. A estimativa de potência a 0,10 transição por ciclo foi 51,07 mW. [Medições do reparo dirigido](evidence/v41-targeted-physical.json)

O segundo reparo dirigido dividiu a última rede com um quinto buffer não inversor. A análise do novo SPEF no OpenSTA registrou **zero violações de setup, hold e transição**. O TritonRoute registrou **zero violações de rota** em 23 minutos, com pico agregado de **5,30 GiB**. A 1,35 ns, as folgas foram +130,51 ps para setup e +26,11 ps para hold. A **800 MHz**, foram **+40,51 ps de setup e +16,11 ps de hold**, com zero violações de transição. O Fmax estimado foi **820,01 MHz**. O tile tem 156.465 células padrão e quatro macros de SRAM. A verificação estrutural reproduziu as conexões das 137.334 instâncias originais após colapsar os cinco buffers. [Medições da variante publicada](evidence/v41-last-slew-physical.json)

O DRC do KLayout sobre o primeiro GDS confirmou 627 marcações em `GATE.S.1` e duas em `GATE.ACTIVE.S.4` antes de atingir o limite separado de 21 GiB. O limite inicial de 9,5 GiB já havia interrompido a primeira tentativa. O primeiro grupo foi reproduzido no canal entre as macros, onde as pontas de gates de células adjacentes diferem por 0,5 nm. Um teste local encurtou as pontas dentro de `GCUT` e preservou as formas `GATE − GCUT`, com queda de 627 para zero nessa regra e nessa região. Um teste separado de `GATE.ACTIVE.S.4` reproduziu uma marcação dentro da célula isolada `AO211x2_ASAP7_75t_R`. O GDS da primeira rota usa a biblioteca original. A checagem completa ficou em aberto e o auditor estrito acusa falha.

Nos GDS dos dois reparos dirigidos, a checagem isolada `GATE.ACTIVE.S.4` voltou a encontrar o espaçamento de 5 nm na célula `AO211x2_ASAP7_75t_R`, ante o mínimo de 9 nm. O critério de DRC independente limpo ficou em aberto. [Primeiro reparo](evidence/v41-targeted-gate-active.lyrdb) · [Variante publicada](evidence/v41-last-slew-gate-active.lyrdb)

O GDSII da variante `last-slew` está disponível compactado. A descompactação gera `6_final.gds`. Os SHA-256 do GDS, DEF e SPEF estão no JSON da variante. [Arquivo GDSII](artifacts/asap7/6_final.gds.zst) · [Medições](evidence/v41-last-slew-physical.json) · [Licença da biblioteca ASAP7](artifacts/asap7/LICENSE-ASAP7-SC.txt)

```bash
zstd -d benchmarks/vexim-tcu-v4/artifacts/asap7/6_final.gds.zst -o 6_final.gds
```

### Potência, vazão e densidade da variante publicada

O OpenSTA estimou 40,77, 51,07 e 71,65 mW a 740,74 MHz para atividades uniformes de 0,05, 0,10 e 0,20 transição por ciclo, com duty de 50%. O caso de 0,10, usado no modelo de placa, inclui 33,26 mW internos, 17,28 mW de chaveamento e 0,532 mW de leakage. É uma estimativa `vectorless` que inclui lógica, clock e os modelos Liberty das SRAMs.

| Modo | Pico calculado (TOPS) | Pico (TOPS/W) | Pico (TOPS/mm²) | GEMM por tile (TOPS) | GEMM por tile (TOPS/W) | GEMM (TOPS/mm²) |
|---|---:|---:|---:|---:|---:|---:|
| INT4/E8M0 denso | 0,759 | 14,85 | 5,13 | 0,102 | 1,99 | 0,686 |
| INT4/E8M0 2:4 | 1,517 | 29,71 | 10,25 | 0,109 | 2,13 | 0,735 |
| INT8 em duas passagens | — | — | — | 0,026 | 0,51 | 0,175 |

O denominador de área é o die roteado de **0,1480 mm²**. O pico usa 512 produtos INT4 por ciclo e conta uma multiplicação e uma adição como duas operações. Em 2:4, o pico e a taxa de GEMM são expressos em operações densas equivalentes, incluindo os pesos omitidos. A taxa sustentada deriva dos ciclos da malha Verilator divididos por quatro tiles, à mesma frequência de 740,74 MHz usada na estimativa de potência. A esparsidade aumentou a vazão do GEMM em 7,2%, contando toda a entrada e a saída. [Dados do modelo](evidence/v41-last-slew-physical.json)

## Projeções de placa de 32 e 64 tiles

O modelo escala grupos independentes de 2 × 2, cada um com o multicast medido em Verilator. Cada configuração compartilha um PHY de 250 mW, LPDDR5 de 200 mW de consumo de base e uma interface de até 32 GB/s. O modelo acrescenta 150 mW para NoC/DMA, 250 mW para o host, 20 pJ por bit transferido e reguladores com 88% de eficiência. O orçamento de entrada é 2,45 W com 50 mW de folga até 2,5 W. O modelo mantém a potência dos tiles ativos mesmo sob limitação de banda. A área projetada soma as áreas dos tiles e a área adicional de NoC, PHY e pads segue sem medição.

O segundo cenário reduz o clock a tensão constante e escala a potência dinâmica e a vazão proporcionalmente. A projeção mantém o leakage dos 32 ou 64 tiles e todo o consumo fixo de placa. Esse cenário supõe que o sistema pode selecionar o clock e que o padrão de atividade por ciclo permanece igual. A simulação de ciclos cobre o tráfego e a execução no array, enquanto o host e a LPDDR5 entram como premissas de energia e banda.

O throughput usa o menor limite entre os ciclos simulados, a banda compartilhada e a banda que cabe no orçamento de potência. Dados do GEMM esparso dão 42,67 operações equivalentes densas por byte de entrada e saída. Os 32 GB/s sozinhos limitam essa carga a 1,37 TOPS equivalentes. Mesmo atribuindo 0 W aos tiles, o orçamento desta placa permitiria 8,16 GB/s ou 0,348 TOPS equivalentes. A projeção INT8 imputa os ciclos e as transferências das duas passagens. A precisão do modo 2:4 e os picos comerciais usam convenções diferentes.

| Configuração | Precisão | Área dos tiles (mm²) | Placa a 740,74 MHz (W) | Clock a 2,45 W (MHz) | Potência (W) | Vazão (TOPS) | Eficiência (TOPS/W) |
|---|---|---:|---:|---:|---:|---:|---:|
| v4.1, 32 tiles | INT4/E8M0 denso | 4,736 | 8,64 | 64,4 | 2,45 | 0,283 | 0,115 |
| v4.1, 32 tiles | INT4/E8M0 2:4 | 4,736 | 8,64 | 65,0 | 2,45 | 0,306 | 0,125 |
| v4.1, 32 tiles | INT8 em duas passagens | 4,736 | 8,64 | 73,5 | 2,45 | 0,082 | 0,034 |
| v4.1, 64 tiles | INT4/E8M0 denso | 9,472 | 10,50 | 31,8 | 2,45 | 0,279 | 0,114 |
| v4.1, 64 tiles | INT4/E8M0 2:4 | 9,472 | 10,50 | 32,1 | 2,45 | 0,302 | 0,123 |
| v4.1, 64 tiles | INT8 em duas passagens | 9,472 | 10,50 | 36,2 | 2,45 | 0,081 | 0,033 |
| Hailo-10H, referência fornecida | INT4 | — | — | — | 2,50 | 40 | 16 |
| Axelera Metis, referência fornecida | INT8 | — | — | — | 14,27 implícitos | 214 | 15 |

O melhor ponto do modelo de placa foi 32 tiles em 2:4. A configuração de 64 tiles consome mais leakage e dispõe de menos potência para transferências no mesmo orçamento. O resultado de 0,125 TOPS/W fica abaixo das referências comerciais, mesmo usando operações densas equivalentes em 2:4. A potência implícita da linha Metis é `214 ÷ 15`.

As referências comerciais usadas no pedido são de 40 TOPS INT4 a 2,5 W para o Hailo-10H e 214 TOPS INT8 a 15 TOPS/W para o Metis. As áreas dos dies e as condições equivalentes de desempenho sustentado permanecem sem confirmação nessa comparação. A métrica da v4.1 é uma projeção da carga GEMM usada acima, com E/S externa e perdas do regulador. [Hailo-10H](https://hailo.ai/products/ai-accelerators/hailo-10h-ai-accelerator/) · [Axelera Metis](https://axelera.ai/metis-ai-platform)

## Reprodução

Use Rust 1.85 ou mais recente, Docker, NumPy, scikit-learn e ONNX.

```bash
docker build -t vexim-tcu-h100 -f benchmarks/vexim-tcu-h100/Dockerfile .
python3 -m pip install numpy==2.3.5 scikit-learn==1.8.0 onnx==1.19.0
bench=benchmarks/vexim-tcu-v4
build=build/vexim-tcu-v41
python3 "$bench/run.py" "$build"

orfs=/workspace/asic-orfs
git clone https://github.com/The-OpenROAD-Project/OpenROAD-flow-scripts.git "$orfs"
git -C "$orfs" checkout 8ba54e723175036fbe1a3541c7a1141cfc4f83b9
export ORFS_IMAGE=openroad/orfs@sha256:581c019dc97bfd0a5fe3f71cfbf3f6781c9922c48e0c2e6c341a1c178ec1ef43
export ORFS_THREADS=4
python3 "$bench/physical/prepare.py" "$build/asap7" --orfs "$orfs"
tile=$(realpath "$build/asap7/tile")
"$bench/physical/run.sh" "$orfs" "$tile/config.mk" grt
cid=$(docker create --entrypoint /bin/true "$ORFS_IMAGE")
docker cp "$cid:/OpenROAD-flow-scripts/tools/install/OpenROAD/bin/openroad" "$build/openroad-stock"
docker rm "$cid"
python3 "$bench/physical/tune-drt-batch.py" "$build/openroad-stock" "$build/openroad-batch32"
export ORFS_OPENROAD_BIN="$build/openroad-batch32" TCU4_DRT_STOCK=1 TCU4_DRT_THREADS=4
"$bench/physical/route.sh" "$orfs" "$tile/config.mk"
export TCU4_KLAYOUT_RSS_KIB=22020096 TCU4_KLAYOUT_VIRTUAL_KIB=29360128
"$bench/physical/audit.sh" "$orfs" "$tile/config.mk" base power
"$bench/physical/eco.sh" "$orfs" "$tile/config.mk"
"$bench/physical/audit.sh" "$orfs" "$tile/config.mk" eco power
"$bench/physical/eco.sh" "$orfs" "$tile/config.mk" base targeted directed
"$bench/physical/audit.sh" "$orfs" "$tile/config.mk" targeted power
"$bench/physical/eco.sh" "$orfs" "$tile/config.mk" targeted last-slew directed \
  |& tee "$build/tile-last-slew-finish.log"
"$bench/physical/audit.sh" "$orfs" "$tile/config.mk" last-slew power
results="$tile/orfs/results/asap7/vexim_tcu_v4_tile"
python3 "$bench/physical/verify-eco-connectivity.py" \
  "$results/base/6_final.v" "$results/last-slew/6_final.v"
python3 "$bench/physical/measure.py" "$build" --variant last-slew
```

O DRC completo aplica o deck ASAP7 original. A execução de referência atingiu o limite separado de memória.

```bash
"$bench/physical/audit.sh" "$orfs" "$tile/config.mk" base drc
```

O diagnóstico exige `klayout==0.30.14` instalado no Python local e grava um relatório separado para `GATE.ACTIVE.S.4`.

```bash
python3 "$orfs/flow/util/klayout_drc.py" \
  --deck="$bench/physical/probe-gate-active.py" \
  --in-gds="$results/last-slew/6_final.gds" --report-file="$build/gate-active.lyrdb"
```

O benchmark deixa os arquivos `VXM4`, saídas RTL e contadores por operação. A ferramenta `vexim-nn` usa `mx4`, `mx4-2:4`, `int8-lo` e `int8-hi` para empacotar o modo de execução. A medição física registra o SHA-256 do GDS, DEF e SPEF e distingue DRC do roteador e DRC independente. O roteamento mantém o limite de RSS agregado de 9,5 GiB, amostrado a cada 250 ms, e um limite de espaço de endereço virtual de 16 GiB. O DRC independente do KLayout usa o deck original ASAP7 com dois workers. Seus limites de memória são configuráveis em separado. [Configuração ASAP7 no ORFS](https://github.com/The-OpenROAD-Project/OpenROAD-flow-scripts/tree/8ba54e723175036fbe1a3541c7a1141cfc4f83b9/flow/platforms/asap7)
