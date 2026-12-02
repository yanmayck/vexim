# Vexim-TCU v5.1

A revisão parte do commit `810169f`. O tile conserva 32 × 32 PEs, com duas multiplicações INT4 por PE a cada ciclo útil. Cada bloco E8M0 agora usa uma porta de SRAM separada para buscar a próxima escala junto ao último par de dados. Uma leitura entrega 16 linhas ou colunas por faixa ativa, e os registradores de linha e coluna distribuem os operandos aos PEs. O snapshot recebe a última soma antes do clear, permitindo que o primeiro par do bloco seguinte entre sem bolha. O DMA usa lanes de peso livres para carregar escalas de ativação. O resultado é escrito em duas faixas de SRAM, duas colunas por ciclo.

Há ICGs explícitos na entrada, nas SRAMs, nos estágios do epílogo e nos quatro grupos de acumuladores. O PE isola os dois operandos por nibble quando um deles é zero. O seletor one-hot substitui o mux binário no início da dobra. O alinhamento reduz a parte esquerda do shifter para 32 bits e detecta saturação antes do deslocamento. A equivalência dessa transformação foi conferida para todos os 4.096 valores de entrada de 12 bits e 48 deslocamentos à esquerda.

O compilador `ffn-plan-v51` reserva dois slots de entrada e dois de saída e planeja blocos de 384 tokens dentro de um orçamento de 5 MiB. A ocupação é 4,809 MiB no denso e 4,433 MiB em 2:4, incluindo pesos, slots de DMA e FIFO. O formato VXM9 usa painéis retangulares, atravessa os grupos de tokens antes de trocar de coluna e mantém tags de peso entre painéis nos dois slots do tile. A economia medida ocorre nas recargas de SRAM a partir do L2. O tile lê os pesos residentes da SRAM a cada frame. Os formatos VXM4 a VXM8 e o plano `ffn-plan-v5` produziram saídas idênticas às da revisão anterior. Num GEMM 2:4 de 1024 × 127 × 1024, o VXM9 reduziu a leitura L2→tile de 2.818.048 para 2.473.984 bytes, preservando as 130.048 saídas e os 36.026 ciclos.

### Verilator

| Carga | Ciclos v5 | Ciclos v5.1 | Utilização v5.1 |
|---|---:|---:|---:|
| GEMM denso | 635.232 | 557.404 | 94,06% |
| GEMM 2:4 | 372.064 | 294.202 | **89,10%** |
| SwiGLU fundido denso, incluindo modelo DMA/epílogo | 2.043.136 | 1.713.480 | **91,79%** |
| SwiGLU fundido 2:4, incluindo modelo DMA/epílogo | 1.244.416 | 914.454 | **86,00%** |
| SwiGLU denso, 4.096 tokens, incluindo modelo DMA/epílogo | 8.006.656 | 6.652.424 | **94,57%** |
| SwiGLU 2:4, 4.096 tokens, incluindo modelo DMA/epílogo | 4.848.640 | 3.493.286 | **90,05%** |

No GEMM esparso, 262.144 ciclos são úteis, 8.465 esperam DMA, 18.472 são de dreno e 5.121 são de controle. O Verilator comparou todas as 1.048.576 saídas por modo. O MLP ONNX em duas passagens INT8 preservou os 3.600 logits e acertou 348 de 360 amostras (96,67%). O bloco Transformer e o teste com bloqueio de saída passaram.

No FFN de 1.024 tokens, foram conferidos 3.145.728 acumuladores INT32 e 131.072 blocos E8M0 empacotados no dreno por modo. O consumidor C++ recebe os beats diretamente do RTL e compara cada tensor empacotado com o quantizador Rust. O produto empacotado alimenta a projeção Down. A aritmética do epílogo fica no co-simulador e seu custo de hardware entra como uma hipótese explícita na projeção. As duas ordens de execução v5.1 têm saídas idênticas, e os tensores finais empacotados conferem com a v5. O hash dos acumuladores Down da v5 muda com o lote de quantização.

O FFN 2:4 mantém 2,4375 MiB de LPDDR5 e sobrepõe 25.344 ciclos de transferências, no modelo com porta serial de 32 bytes/ciclo. A leitura L2→tile cai de 75 para 61,875 MiB. O consumo total de portas do L2, incluindo DMA, epílogo e LPDDR5, cai de 102,5625 para 73,4375 MiB. A ocupação medida nos ciclos RTL do FFN esparso é de 91,45%.

Com 4.096 tokens, foram conferidos 12.582.912 acumuladores INT32 e 524.288 blocos E8M0 produzidos pelo consumidor do dreno por modo. A leitura L2→tile esparsa cai de 300,000 para 244,875 MiB, e 135.936 ciclos de transferência LPDDR5 ficam sobrepostos. Os dados registram o número de pulsos habilitados nas 347 saídas de clock e as transições dos 1.024 bits de `load_data` a partir do Verilator. [Simulação de 1.024 tokens](evidence/v51-simulation.json) · [FFN de 4.096 tokens](evidence/v51-ffn4096.json) · [Teste do VXM9](evidence/v51-weight-stationary.json)

### Fluxo ASAP7 da v5.1

A síntese mapeou 910.727 células padrão, uma redução de 18,7%, e 56 macros SRAM, com área total de instâncias de 0,240745 mm². O Yosys sintetiza o PE compartilhado uma vez e mantém suas 1.024 instâncias, reduzindo o mapeamento de 27min28s para 8min16s. O alvo inicial é 2.700 ps, com atraso de E/S de 135 ps igual ao da v5. O clock mais lento dá margem para reparar temporização e a potência dinâmica é comparada no mesmo ponto de referência de 740,74 MHz.

O placement global reduziu o HPWL de 11,35 para 8,36 m. O resizer do placement inseriu 26.116 buffers, ante 45.310 na v5. Na CTS balanceada, o pior setup passou a ocorrer entre `fold_select[0]` e `dot_q`, com +1.143,70 ps. O pior hold foi de −726,49 ps, de `load_data[190]` ao registrador de ingresso `engine.ingress[6].data_q[62]`. O reparo geral de hold com margem de 45 ps atingiu o limite de 60.308 buffers. O reparo focado no ingresso estagnou com o pior caminho em −702,65 ps. O checkpoint escolhido conserva os 135 ps de E/S e inclui o reparo de setup e transição, que inseriu 57 buffers após a CTS.

O acesso aos pinos processou 593.293 grupos em 30min15s, com pico de 5,43 GiB de RSS agregado. O FastRoute concluiu 961.438 redes em 3min01s, com **zero excesso de trilhas**. O comprimento estimado pós-GRT passou de 15,90 para **11,95 m**. A etapa da rota usou 6,36 GiB de RSS agregado.

O die de 0,4225 mm² terminou com 1.005.033 células padrão e 56 SRAMs, em 0,257172 mm² de área de instâncias. A STA pós-GRT estimou **678,42 MHz de Fmax de setup**. Em 2.700 ps houve **zero violações de setup** (+1.225,98 ps), **17.801 de hold** (−761,31 ps), 52 de transição e uma de capacitância. O pior hold final liga `load_addr[58]` a `engine.ingress[4].addr_q[3]`. O pico agregado da medição fixa foi 8,07 GiB.

Com atividade fixa de 0,10, o OpenSTA estimou **308,43 mW** em 370,37 MHz, dos quais 301,14 mW são dinâmicos e 7,29 mW são leakage. A 740,74 MHz, a mesma potência dinâmica normalizada sobe de **551,57 mW na v5 para 602,28 mW na v5.1** (+9,2%). Na mesma referência, a árvore de clock passou de 182,23 para 232,28 mW dinâmicos, e as SRAMs passaram de 73,80 para 114,00 mW. A lógica combinacional caiu de 143,85 para 108,01 mW. A meta de reduzir a potência dinâmica em 35% ficou em aberto no teste com premissa comum.

No FFN 2:4 de 4.096 tokens, as portas da SRAM de dados e de escalas receberam pulsos em 35,78% e 9,07% dos ciclos em média. Os quatro grupos de acumuladores receberam pulsos em 22,87%. O OpenSTA anotou as 347 saídas de clock e os 1.024 bits de carga, que apresentaram 0,25461 transição por bit por ciclo. Os demais 3.220.631 pinos ficaram sem anotação direta e dependem da propagação estatística. Esse cenário mostrou **199,82 mW** em 370,37 MHz, com **385,06 mW dinâmicos** normalizados a 740,74 MHz. O OpenSTA reportou que a propagação de atividade pelos registradores chegou a 50 passagens sem convergir. O resultado anotado é uma sensibilidade do modelo. O pico agregado foi 8,40 GiB, e o fluxo físico terminou na GRT.

### Roofline de placa em 2,45 W

| Revisão e carga 2:4 | Cenário de potência | Tiles | Clock projetado (MHz) | TOPS sustentados projetados | TOPS/W |
|---|---|---:|---:|---:|---:|
| v4.2 SRAM, GEMM 1024³ | 0,10 | 32 × 16² | 40,51 | 1,897 | 0,774 |
| v5, FFN fundido de 4.096 tokens | 0,10 | 8 × 32² | 192,48 | 8,184 | 3,340 |
| v5, FFN fundido de 4.096 tokens | 0,10 | 16 × 32² | 103,73 | 5,421 | 2,213 |
| v5.1, FFN fundido de 1.024 tokens | 0,10 | 8 × 32² | 140,17 | 7,900 | 3,225 |
| v5.1, FFN fundido de 1.024 tokens | 0,10 | 16 × 32² | 77,95 | 5,634 | 2,300 |
| v5.1, FFN fundido de 4.096 tokens | 0,10 | 8 × 32² | 161,61 | **9,538** | **3,893** |
| v5.1, FFN fundido de 4.096 tokens | 0,10 | 16 × 32² | 86,86 | 6,422 | 2,621 |
| v5.1, FFN fundido de 4.096 tokens | Atividade parcialmente anotada | 8 × 32² | 217,55 | **12,839** | **5,240** |
| v5.1, FFN fundido de 4.096 tokens | Atividade parcialmente anotada | 16 × 32² | 121,95 | 9,017 | 3,680 |

As operações 2:4 são densas equivalentes. O L2 esparso com 568 macros soma 1,5864 mm² de contorno LEF, com porta efetiva de 864 bytes/ciclo. Para o epílogo de streaming, o modelo cobra uma provisão dinâmica de 50 mW por tile a 740,74 MHz enquanto processa beats, escalada pelo clock e pela fração de ciclos ativos. O restante mantém 540 mW fixos, LPDDR5 de 32 GB/s a 20 pJ/bit, custo variável de PHY e regulador de 88%. As linhas de placa combinam simulação de tile, potência estimada e escalonamento modelado. As violações de hold ainda impedem o fechamento do tile. [Modelo de 1.024 tokens](evidence/v51-projection1024.json) · [Modelo de 4.096 tokens](evidence/v51-projection4096.json)

O teste de atribuição mantém a potência da v5 e o FFN de 4.096 tokens em oito tiles. O RTL e o DMA da v5.1, executando o plano de 128 tokens da v5, elevam a projeção de **8,184 para 9,543 TOPS** (+1,358). O plano v5.1, com reuso e sobreposição, leva a **10,287 TOPS** (+0,745). Ao aplicar a potência pós-GRT da v5.1 com atividade fixa, ela cai para **9,538 TOPS** (−0,750). No cenário de atividade parcialmente anotada, a última troca leva a **12,839 TOPS** (+2,552). Essa última diferença inclui a mudança de premissa de atividade. [Simulação da ablação](evidence/v51-ablation-v5-schedule4096.json)

Para oito tiles, 13 TOPS exigiriam 3,058 W no cenário fixo ou 2,471 W no cenário parcialmente anotado. A hipótese de todos os bancos L2 na atividade do teste de SRAM reduz o melhor cenário anotado a **10,569 TOPS**. Com 16 tiles, a porta compartilhada do L2 limita a alimentação a 54,77 TOPS na frequência de referência, diante de 87,43 TOPS dos ciclos RTL nessa mesma frequência. A potência é o primeiro limitador na projeção de 2,45 W para as duas configurações.

### Reprodução da v5.1

```bash
bench=benchmarks/vexim-tcu-v5
out=$(realpath -m build/vexim-tcu-v51)
large="$out/batch4096"
python3 "$bench/run.py" "$out" --v51 --gemm1024 --fused-ffn
mkdir -p "$large/rust/release" "$large/verilator"
ln -sf "$out/rust/release/vexim-nn" "$large/rust/release/"
ln -sf "$out/verilator/Vvexim_tcu_v42_mesh" "$large/verilator/"
python3 "$bench/run.py" "$large" --reuse-build --v51 --gemm1024 --fused-ffn --ffn-tokens 4096
export ORFS_THREADS=3 VEXIM_GRT_ACTIVITY_SIMULATION="$large/simulation.json"
"$bench/grt.sh" --v51 "$orfs" "$out"
python3 "$bench/project.py" "$large" --v51 --physical-build "$out" --orfs "$orfs" \
  --l2-build "$v42_build" > "$large/projection.json"
```

Para repetir a ablação de escalonamento, use o binário v5.1 de Verilator em um diretório separado e execute `run.py --reuse-build --gemm1024 --fused-ffn --ffn-tokens 4096` para selecionar o plano anterior. Passe o `simulation.json` resultante a `project.py --v5-schedule-on-v51`.

## Vexim-TCU v5 como referência

O tile reúne **2.048 MACs INT4 em um array de 32×32**. Cada PE da v4.2 fornece dois produtos por ciclo. As 32 linhas mantêm clock gating e zero isolation. Uma máquina de estados controla as duas metades dos operandos, incluindo ping-pong, carregamento de escalas E8M0 e reserva dos resultados. A dobra de parciais tem oito colunas em paralelo por linha e mantém quatro grupos por bloco E8M0. A saída registrada armazena uma coluna de 32 valores em quatro SRAMs de 256 bits. O comando seguinte pode começar durante as onze últimas escritas do resultado anterior. O primeiro snapshot do novo comando chega depois dessas escritas, inclusive com K=16 em 2:4.

## Compilador e fusão

`vexim-nn ffn-plan-v5 1024 1024 1024` planeja oito blocos de 128 tokens. O plano fixa a ordem das operações DMA e as janelas de vida de cada buffer. O compilador verifica capacidade e colisões no L2 e pode reduzir o bloco para caber no orçamento fornecido. As três matrizes de pesos são carregadas uma vez e os dois painéis de DMA ocupam 576 KiB. A reserva total é **3,39 MiB densa** ou **3,02 MiB em 2:4**. Cada bloco executa Up, Gate e Down no RTL do tile. O harness modela o L2, o cálculo de `Up × SiLU(Gate)` e dois estágios de empacotamento com 32 valores por ciclo. O último tensor sai em INT4/E8M0 nos dois caminhos, com nove bytes por bloco de 16 valores. Os resultados INT32 de cada GEMM também são comparados.

O backend reutiliza as faixas de operandos já empacotadas ao emitir painéis e calcula a referência em slices contíguos com a mesma ordem de acumulação. Em cinco compilações release do GEMM 1024³ esparso, a mediana de CPU da v4.2 passou de 1,330 s para **0,221 s na v5**, com o VXM5 idêntico. Um segundo teste do VXM7 registrou 1,669 s e 0,234 s. As verificações de compatibilidade cobriram VXM4 a VXM7, as duas metades INT8 e os formatos com cauda de K. A medição se refere à compilação. Os ciclos de inferência são medidos à parte. [Comando, commits e medições individuais](evidence/compiler.json)

O VXM8 agrupa as operações da mesma coluna para cada painel L2. Cada slot ping-pong mantém a última coluna de pesos que recebeu. Quando outro frame usa essa coluna no mesmo slot, os dados de ativação são carregados e os pesos continuam na SRAM do tile. O GEMM 2:4 economizou **10,5 MiB de DMA local**, de 32,0 para 21,5 MiB. No GEMM denso, a leitura caiu de 36,0 para 22,5 MiB. A execução isolada consumiu os mesmos ciclos com e sem essa retenção, pois o DMA já sobrepunha a computação. A menor demanda ao L2 entra no modelo de 8 e 16 tiles.

| SwiGLU 1024×1024×1024 | Leitura + escrita com spill | Leitura + escrita residente | Operações densas equivalentes/byte residente |
|---|---:|---:|---:|
| INT4/E8M0 denso | 19,9375 MiB | 2,8125 MiB | 2.184,5 |
| INT4/E8M0 2:4 | 19,5625 MiB | 2,4375 MiB | **2.520,6** |

Os dois esquemas conferem 3.145.728 resultados INT32 por modo e produzem a mesma saída INT4/E8M0 empacotada. Ambos pagam uma carga inicial dos pesos. O esquema com spill escreve e relê Up, Gate e o produto entre estágios. O modelo de serviço da memória cobra 32 bytes por ciclo e os mantém separados dos ciclos do tile.

| SwiGLU 1024 tokens | Ciclos RTL | Computação | Espera de carga | Dreno | Controle | Ciclos fim a fim com spill | Ciclos fim a fim residente |
|---|---:|---:|---:|---:|---:|---:|---:|
| INT4/E8M0 denso | 1.885.440 | 1.572.864 | 7.368 | 96.288 | 208.920 | 2.604.288 | 2.043.136 |
| INT4/E8M0 2:4 | 1.099.008 | 786.432 | 7.368 | 96.288 | 208.920 | 1.805.568 | 1.244.416 |

Com fusão, a fração de ciclos úteis de ponta a ponta passa de 60,40% para 76,98% no denso e de 43,56% para 63,20% em 2:4. A sequência de GEMMs usa o mesmo número de ciclos no RTL. O ganho de latência fim a fim vem das transferências externas evitadas. Para uma execução em 2:4, a 20 pJ/bit, a energia de transferência da LPDDR5 cai de 3,282 para 0,409 mJ, antes dos custos de repouso, PHY e SRAM.

No lote extra de 4.096 tokens, o mesmo L2 atende 32 blocos de 128 tokens. Com a fusão ligada, o tráfego externo cai de 74,6875 para 6,1875 MiB no denso e de 74,3125 para 5,8125 MiB em 2:4. A intensidade residente chega a **3.971,9** e **4.228,1 ops/byte**, respectivamente. Os 12.582.912 resultados INT32 de cada modo e os 4.194.304 resultados finais empacotados passaram na comparação com e sem spill. [Contadores e hashes](evidence/ffn4096.json)

## Validação no Verilator

| GEMM 1024³ | Ciclos | Computação | Espera de carga | Dreno | Controle | Utilização |
|---|---:|---:|---:|---:|---:|---:|
| INT4/E8M0 denso | 635.232 | 524.288 | 9.523 | 31.788 | 69.633 | 82,53% |
| INT4/E8M0 2:4 | 372.064 | 262.144 | 8.499 | 31.788 | 69.633 | **70,46%** |

O dreno sobreposto retirou 11.253 ciclos de espera em cada modo. As 1.048.576 saídas de cada GEMM coincidiram com a v4.2. Os 3.600 logits da inferência de dígitos coincidiram com o MLP ONNX em duas passagens INT8, com 348 acertos em 360 amostras. O bloco Transformer, o teste de outliers e o dreno com bloqueio prolongado da saída passaram.

No teste sintético de outliers de 30×, o MSE cai de 35,84 em INT4 simétrico para 10,29 em INT4/E8M0 denso (−71,3%), e a similaridade cosseno sobe de 0,9529 para 0,9866. Com poda 2:4, o MSE sobe a 73,62 nesse mesmo teste. No MLP de dígitos, INT4/E8M0 obteve 337/360 (93,61%) no denso e 321/360 (89,17%) no esparso. Os 96,67% correspondem às duas passagens INT8. [Resultados completos](evidence/simulation.json)

## ASAP7

O Yosys mapeou **1.119.840 células padrão e 36 SRAMs** em **0,231375 mm²** de área de instâncias. A área mapeada é 28,9% menor que a soma de quatro tiles v4.2 com dreno em SRAM e saída registrada, que entregam o mesmo número de MACs. As SRAMs passam de 72 para 36, e a área das células padrão sobe de 0,134263 para 0,135774 mm². A síntese preservou a hierarquia dos PEs para limitar o consumo de RAM. O mapeamento focado em área foi interrompido pelo monitor ao ultrapassar o teto de 9,5 GiB. O floorplan de 650 × 650 µm usa 12 µm de canal entre macros e densidade-alvo de 0,62. Com 0,52, os halos e a área virtual das células excediam o espaço disponível. Os pinos usam distância mínima de 0,34 µm antes do placement principal.

O fluxo físico usou ASAP7 no canto BC (células FF) e macros preditivas FakeRAM. O cálculo de acesso aos pinos salvou 773.630 grupos no OpenDB em 31min25s, com pico agregado de 6,26 GiB. O FastRoute recarregou esse checkpoint em um processo separado e roteou **1.183.163 redes**, somando 15,90 m de fios estimados, com **zero excesso de trilhas**. A rota levou 4min39s e usou 7,63 GiB de RSS agregado. O perfil de estimativa usou uma thread, sem otimização baseada em resistência ou reparos incrementais de timing e antena. Os parasitas vieram da rota global para análise em outro processo.

O die de **0,4225 mm²** terminou com **1.220.550 células padrão e 36 SRAMs**, somando 0,251789 mm² de área de instâncias. A STA estimou **523,55 MHz** de Fmax. Na restrição de 1.350 ps, setup ficou em −560,04 ps (5.383 violações) e hold em −767,44 ps (15.062 violações). O pior caminho de setup liga `engine.group[0]` ao registrador `engine.epilogue_rows[18].lanes[7].dot_q[1]`. Restaram 52 violações de transição e 14 de capacitância. Reduzir o clock no modelo de placa resolve o orçamento de potência. O fechamento de hold ainda exige correção física.

O OpenSTA estimou **556,30 mW** a 740,74 MHz com atividade de 0,10 por ciclo e duty de 0,5. São 382,05 mW internos, 169,52 mW de chaveamento e 4,74 mW de leakage, com 182,25 mW no grupo da árvore de clock. A potência de referência serve à normalização do modelo e os clocks projetados respeitam o Fmax da STA. Para atividades de 0,05 e 0,20, os totais foram 470,77 e 727,20 mW. A análise consumiu **9,44 GiB de RSS agregado**, abaixo do teto de 9,5 GiB. A etapa física termina na rota global. [Métricas e projeções reproduzíveis](evidence/projection.json)

## Projeção de placa em 2,45 W

O GEMM reserva **576 KiB de L2** em 72 macros, com contorno de 0,2011 mm². O FFN residente acrescenta a memória de trabalho e os pesos, totalizando 386 macros em 2:4 (3,016 MiB e **1,0781 mm²**) ou 434 no denso (3,391 MiB e 1,2122 mm²). São áreas de macros antes dos controladores e interconexões. O L2 atende até 864 bytes por ciclo no modelo, incluindo acessos dos tiles, LPDDR5 e epílogo. O cenário principal mantém a atividade de cada banco proporcional ao serviço. A sensibilidade com todos os bancos ativos também está nos dados.

| Configuração | Tiles | LPDDR5 leitura + escrita (MiB) | Ops/byte | Clock projetado (MHz) | Placa (W) | TOPS | TOPS/W |
|---|---:|---:|---:|---:|---:|---:|---:|
| v4.1, referência fornecida no pedido | — | — | — | — | 2,45 | 0,395 | 0,161 |
| v4.2 SRAM, GEMM 2:4 | 32 | 8,000 | 256,0 | 40,51 | 2,45 | 1,897 | 0,774 |
| v5, GEMM denso | 8 | 8,500 | 240,9 | 62,74 | 2,45 | 1,697 | 0,693 |
| v5, GEMM denso | 16 | 8,500 | 240,9 | 32,25 | 2,45 | 1,630 | 0,665 |
| v5, GEMM 2:4 | 8 | 8,000 | 256,0 | 42,98 | 2,45 | **1,985** | 0,810 |
| v5, GEMM 2:4 | 16 | 8,000 | 256,0 | 32,65 | 2,45 | 1,725 | 0,704 |
| v5, FFN denso fundido, 1.024 tokens | 8 | 2,813 | 2.184,5 | 187,43 | 2,45 | 4,728 | 1,930 |
| v5, FFN denso fundido, 1.024 tokens | 16 | 2,813 | 2.184,5 | 92,55 | 2,45 | 4,510 | 1,841 |
| v5, FFN 2:4 com spill, 1.024 tokens | 8 | 19,563 | 314,1 | 71,28 | 2,45 | 2,035 | 0,830 |
| v5, FFN 2:4 com spill, 1.024 tokens | 16 | 19,563 | 314,1 | 39,43 | 2,45 | 1,884 | 0,769 |
| v5, FFN 2:4 fundido, 1.024 tokens | 8 | 2,438 | 2.520,6 | 169,71 | 2,45 | **7,029** | **2,869** |
| v5, FFN 2:4 fundido, 1.024 tokens | 16 | 2,438 | 2.520,6 | 94,70 | 2,45 | 4,901 | 2,001 |
| v5, FFN 2:4 fundido, 4.096 tokens | 8 | 5,813 | 4.228,1 | 192,48 | 2,45 | **8,184** | **3,340** |
| v5, FFN 2:4 fundido, 4.096 tokens | 16 | 5,813 | 4.228,1 | 103,73 | 2,45 | 5,421 | 2,213 |
| Hailo-10H, pico nominal INT4 | — | — | — | — | 2,50 | 40 | 16 |
| Axelera Metis, pico nominal INT8 | — | — | — | — | 14,27 implícitos | 214 | 15 |

Os resultados 2:4 contam operações densas equivalentes. As linhas da v5 estimam uma placa a partir dos ciclos de um tile, do GRT, do OpenSTA e de um modelo de L2, NoC, memória e epílogo. Os picos comerciais usam as referências fornecidas. A linha v4.2 vem do layout com dreno em SRAM e modelo de repouso. A v4.1 também tinha uma projeção de 0,929 TOPS no GEMM 1024³ com 12 MiB de tráfego após reuso idealizado e sem custo físico de L2. [Relatório v4.2](../vexim-tcu-v4/report.md) · [Hailo-10H](https://hailo.ai/products/ai-accelerators/hailo-10h-ai-accelerator/) · [Axelera Metis](https://axelera.ai/metis-ai-platform)

No GEMM 2:4 com oito tiles, só a transferência LPDDR5 cobra **1,240 W** dos 2,156 W disponíveis após o regulador. O teto de banda de 32 GB/s nesse GEMM é **8,192 TOPS**. Fundir o FFN de 1.024 tokens eleva a projeção de **2,035 para 7,029 TOPS** no mesmo orçamento. Com todos os bancos na atividade do teste de SRAM, ela fica em 6,345 TOPS. Na configuração com 16 tiles, a porta compartilhada do L2 limita a alimentação a 38,34 TOPS nominais no FFN de 1.024 tokens, enquanto os ciclos do RTL projetam 61,36 TOPS na mesma frequência de referência. O custo dos tiles adicionais força a placa a operar em clock mais baixo.

O melhor caso foi o FFN 2:4 de 4.096 tokens com oito tiles. Os **8,184 TOPS projetados** usam 1,147 W dinâmicos nos tiles, 0,310 W para transferências LPDDR5 e 0,088 W de L2, além do repouso, leakage dos tiles, PHY, NoC e regulador. Com todos os bancos na atividade do teste, o modelo projeta 7,294 TOPS. Para sustentar **10 TOPS** na mesma carga com o mesmo clock de referência para potência, o orçamento subiria para **2,833 W**. A 2,45 W, a potência dinâmica por tile na referência teria de baixar de **551,57 para 418,94 mW** (−24,0%), mantendo as demais premissas. O clock necessário seria 235,19 MHz. A potência de placa é o primeiro limite nesse cenário. [Projeção do lote maior](evidence/projection4096.json)

## Reprodução

Use Python com NumPy, scikit-learn e ONNX, Rust 1.85 ou mais recente e a imagem Verilator dos benchmarks anteriores. Use também a versão ORFS/ASAP7 fixada no relatório da v4.2. `l2-power.log` vem da caracterização da SRAM `fakeram7_256x256` da v4.2.

```bash
out=build/vexim-tcu-v5
bench=benchmarks/vexim-tcu-v5
python3 "$bench/run.py" "$out" --gemm1024 --fused-ffn
export ORFS_THREADS=3
"$bench/grt.sh" "$orfs" "$out"
python3 "$bench/project.py" "$out" --orfs "$orfs" --l2-build "$v42_build" > "$out/projection.json"
```

Para repetir a análise com o lote maior, execute `run.py` em outro diretório com `--gemm1024 --fused-ffn --ffn-tokens 4096`. Passe esse diretório a `project.py` e use `--physical-build "$out"` para reaproveitar a mesma rota global.

O alvo físico da revisão é `grt`. A potência normalizada usa atividade de 0,10 por ciclo e duty de 0,5. A projeção de placa usa 2,45 W na entrada, regulador a 88%, 540 mW fixos, 20 pJ/bit de LPDDR5, atividade do PHY e potência dos bancos L2. O piso para 10 TOPS, considerando somente memória e PHY após os 540 mW fixos, é 1.030,7 operações por byte. A potência dos tiles e do L2 eleva o requisito.
