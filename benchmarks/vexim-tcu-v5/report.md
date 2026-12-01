# Vexim-TCU v5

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

## Reprodução

Use Python com NumPy, scikit-learn e ONNX, Rust 1.85 ou mais recente e a imagem Verilator dos benchmarks anteriores. Use também a versão ORFS/ASAP7 fixada no relatório da v4.2. `l2-power.log` vem da caracterização da SRAM `fakeram7_256x256` da v4.2.

```bash
out=build/vexim-tcu-v5
bench=benchmarks/vexim-tcu-v5
python3 "$bench/run.py" "$out" --gemm1024 --fused-ffn
"$bench/grt.sh" "$orfs" "$out"
python3 "$bench/project.py" "$out" --orfs "$orfs" --l2-build "$v42_build" > "$out/projection.json"
```

Para repetir a análise com o lote maior, execute `run.py` em outro diretório com `--gemm1024 --fused-ffn --ffn-tokens 4096`. Passe esse diretório a `project.py` e use `--physical-build "$out"` para reaproveitar a mesma rota global.

O alvo físico da revisão é `grt`. A potência normalizada usa atividade de 0,10 por ciclo e duty de 0,5. A projeção de placa usa 2,45 W na entrada, regulador a 88%, 540 mW fixos, 20 pJ/bit de LPDDR5, atividade do PHY e potência dos bancos L2. O piso para 10 TOPS, considerando somente memória e PHY após os 540 mW fixos, é 1.030,7 operações por byte. A potência dos tiles e do L2 eleva o requisito.
