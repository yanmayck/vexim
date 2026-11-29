# Vexim-TCU v4 para Edge AI

A v4 demonstrou a execução de INT8 e de inteiro de 4 bits com microscaling nas quatro unidades de cálculo. No MLP de dígitos, o fallback INT8 reproduziu os 3.600 logits da referência ONNX. O formato de 4 bits reduziu fortemente o erro com outliers sintéticos, mas perdeu acurácia na classificação. A meta comercial exige comparar a alimentação de uma placa completa, validar a qualidade em modelos treinados de linguagem e medir uma área comparável de silício.

## Formato e arquitetura

- O OCP MX v1.0 define MXFP4 e MXINT8. A v4 usa **INT4/E8M0**, um formato experimental com inteiros assinados em complemento de dois, escala `2^(E−127)` por bloco e código `255` reservado. Os blocos têm 16 ou 32 elementos. O quantizador usa códigos simétricos de −7 a 7 e seleciona, entre três escalas potências de dois, a de menor erro quadrático de reconstrução. [OCP MX v1.0](https://www.opencompute.org/documents/ocp-microscaling-formats-mx-v1-0-spec-final-pdf) · [Referência de formatos da Microsoft](https://github.com/microsoft/microxcaling/tree/7bc41952de394f5cc5e782baf132e7c7542eb4e4)
- Cada tile tem uma matriz de 16 × 16 PEs com difusão de operandos por linhas e colunas. Cada PE reutiliza dois multiplicadores pequenos no INT8 e emite duas multiplicações INT4 independentes por ciclo em modo compactado. Em 2:4, cada peso conserva dois índices por grupo de quatro, e o PE reúne as duas ativações correspondentes. O pico 2:4 expresso em operações equivalentes densas conta também os dois zeros omitidos.
- A soma de cada bloco permanece em 21 bits dentro dos PEs. Dezesseis shifters, um por linha, alinham essas somas para a escala comum de saída. Shifts à direita arredondam para o par mais próximo. A acumulação ao longo de K satura em INT32. As 16 escritas de alinhamento por bloco representam um custo importante em ciclos.
- Quatro bancos SRAM de 2.048 × 128 bits fornecem 128 KiB por tile. A e B são compartilhados pelos vizinhos a leste e ao sul por links registrados de 128 bits. Cada beat tem um consumidor local e um vizinho. O DMA prepara um frame de cada vez e o próximo frame espera a saída do atual.
- O clock dos acumuladores parciais é chaveado por linha. Cada PE também isola as entradas dos multiplicadores e mantém o acumulador quando seus termos estão inativos. O teste com A todo zero registrou 192 pulsos de linha para limpar acumuladores, equivalentes a 1,60% dos 11.968 pulsos de uma implementação que acionasse o clock dos acumuladores a cada ciclo do frame. Essa contagem cobre os registradores parciais e independe da estimativa de potência.
- O RTL da v4 é SystemVerilog. O `vexim-nn` em Rust empacota comandos para a malha a partir de matrizes FP32 ou INT8, gera a referência escalar e pode podar os pesos por magnitude em 2:4. A orquestração Python importa o subconjunto ONNX da v3 e executa viés, requantização, ReLU, GELU, LayerNorm, atenção causal e resíduos no host. Os ciclos e a contagem de operações abaixo cobrem as projeções realizadas no Verilator e o tráfego modelado.

## Resultado de simulação

### MLP ONNX de dígitos

| Modo | Classificações corretas | Acurácia | Ciclos RTL |
|---|---:|---:|---:|
| Referência ONNX da v3 | 348/360 | 96,67% | — |
| v4 INT8 | 348/360 | 96,67% | 6.912 |
| INT4 simétrico por eixo, CPU | 337/360 | 93,61% | — |
| INT4/E8M0 B16 denso | 337/360 | 93,61% | 6.300 |
| INT4/E8M0 B32 denso | 327/360 | 90,83% | 4.752 |
| INT4/E8M0 B32 2:4 | 302/360 | 83,89% | 4.176 |
| Camada oculta INT8, classificador B16 | 341/360 | 94,72% | 7.572 |
| Camada oculta B16, classificador INT8 | 345/360 | 95,83% | 6.936 |

A última configuração perdeu três acertos, 0,83 ponto percentual, com a camada oculta em 4 bits. Usar INT8 em ambas as camadas preservou toda a acurácia e todos os logits.

### Outliers no produto de matrizes

A referência calcula a mesma multiplicação em FP32. As linhas de A têm quatro canais com magnitude multiplicada por 10, 20 ou 30 em K = 256. O INT4 e INT8 convencionais usam escala flutuante por linha de A e por coluna de B. Cada célula mostra MSE e cosseno em relação à saída FP32.

| Multiplicador dos canais | INT4 convencional | INT4/E8M0 B16 | INT4/E8M0 B32 | INT4/E8M0 B32 2:4 | INT8 convencional |
|---|---:|---:|---:|---:|---:|
| 10× | 11,277 / 0,92690 | 2,471 / 0,98255 | 3,522 / 0,97519 | 13,870 / 0,89779 | 0,034 / 0,99976 |
| 20× | 26,821 / 0,92839 | 5,606 / 0,98507 | 8,627 / 0,97700 | 38,448 / 0,89272 | 0,134 / 0,99964 |
| 30× | 35,839 / 0,95292 | 10,294 / 0,98659 | 14,164 / 0,98152 | 76,416 / 0,89564 | 0,310 / 0,99960 |

No teste de 30×, B16 reduziu o MSE em **71,3%** frente ao INT4 convencional. A poda simples em 2:4 perdeu informação, com efeito maior que o ganho de microscaling nesses casos. Os pesos são sintéticos. Perplexidade, geração de texto e qualidade em modelos treinados ficam fora do escopo desse teste.

### Transformer e tráfego de SRAM

| Modo do Transformer sintético, 36 tokens | Ciclos das seis projeções | Leitura DMA | Escrita DMA | MSE / cosseno da saída |
|---|---:|---:|---:|---:|
| INT8 | 6.048 | 131.072 B | 114.688 B | 0 / 1,000000 |
| INT4/E8M0 B16 denso | 5.500 | 73.728 B | 114.688 B | 0,71745 / 0,999556 |
| INT4/E8M0 B32 denso | 4.132 | 69.632 B | 114.688 B | 0,72569 / 0,999551 |
| INT4/E8M0 B32 2:4 | 3.616 | 61.440 B | 114.688 B | 1,85373 / 0,998854 |

As seis projeções produziram 16.128 valores que foram conferidos bit a bit em cada modo. Os ciclos em B32 esparso caíram 40,2% e o total de leitura mais escrita DMA caiu 28,3% frente ao INT8. O GEMM 64 × 64 × 256 com os mesmos pesos já podados produziu saídas idênticas nos modos B32 denso e 2:4. Nesse GEMM, a v4 fez 2.784, 1.828 e 1.572 ciclos e leu 65.536, 34.816 e 30.720 bytes em INT8, B32 denso e B32 2:4. Cada modo escreveu 16.384 bytes. Os contadores incluem padding e os quatro streams. Os bytes encaminhados internamente igualaram os bytes lidos externamente, pois cada beat foi entregue a dois tiles.

Na mesma dimensão de GEMM, a v3 em 2:4 fez 1.296 ciclos e leu 57.856 bytes. A v4 B32 esparsa leu 46,9% menos bytes e levou 21,3% mais ciclos. A diferença de ciclos inclui os shifts de bloco, o escalonamento DMA sem prefetch e a escrita INT32. Os fixtures das duas versões são independentes. [Contadores e configuração da v3](../vexim-tcu-v3/README.md)

## Comparação física e comercial

| Projeto e escopo | Precisão do pico | TOPS de pico | Potência de referência | TOPS/W | Área | TOPS/mm² |
|---|---|---:|---:|---:|---:|---:|
| Vexim-TCU v2, um tile ASAP7 pós-rota | INT8 denso | 0,478 | 130,24 mW | 3,67 | 0,253 mm² de die | 1,89 |
| Vexim-TCU v3, 2 × 2 ASAP7 sintetizado | INT8 denso / 2:4 equivalentes | — | — | — | 0,820 mm² de células + macros | — |
| Vexim-TCU v4, um tile ASAP7, estimativa da rota global | INT8 denso | 0,116 | 18,38 mW | 6,33 | 0,2016 mm² de die | 0,58 |
| Vexim-TCU v4, um tile ASAP7, estimativa da rota global | INT4/E8M0 denso | 0,233 | 18,38 mW | 12,66 | 0,2016 mm² de die | 1,15 |
| Vexim-TCU v4, um tile ASAP7, estimativa da rota global | INT4/E8M0 2:4, equivalente denso | 0,465 | 18,38 mW | 25,33 | 0,2016 mm² de die | 2,31 |
| Vexim-TCU v4, 2 × 2 ASAP7 sintetizado | INT8 / INT4/E8M0 | — | — | — | 0,318 mm² de células + macros | — |
| Hailo-10H, referência comercial | INT8 / INT4 | 20 / 40 | 2,5 W | 8 / 16 | — | — |
| Axelera Metis, referência comercial | INT8 | 214 | — | 15 | — | — |

Os números v2 usam STA e estimativa vectorless no ponto varrido de 0,93388 GHz. Essa variante registrou 817 violações de transição. A revisão ECO v3 sobre o mesmo tile teve 77 violações de transição residuais. A área da malha v3 é soma de instâncias e SRAMs na netlist mapeada.

A síntese da malha v4 totalizou 1.234.881 células padrão, incluindo 64 clock gates, e 16 SRAMs preditivas. A área mapeada de 0,31796 mm² ficou 61,2% abaixo da v3. A redução vem das SRAMs, que passaram de 64 para 16 macros. A lógica padrão cresceu de 0,11122 para 0,14069 mm². O tile isolado antes do posicionamento tem 308.079 células padrão e quatro SRAMs em 0,07941 mm² mapeados.

O primeiro CTS a 1,8 ns encontrou folga de setup de −1,944 ns em estimativa de fios. O caminho crítico ia do registrador de modo ao acumulador de um PE. A rodada física de referência usa 4,4 ns a partir do CTS, com relógios propagados e o mesmo orçamento de E/S de 10% do período. O posicionamento inicial prioriza roteabilidade e deixa o reparo de temporização para os estágios com estimativa de fios e árvores de clock.

O checkpoint de roteamento global fechou em zero excesso de capacidade e zero violações estimadas de setup, hold e transição. As folgas estimadas foram +908,83 ps para setup e +29,18 ps para hold. O pico de memória do OpenROAD nessa etapa foi 5,49 GiB. Os [dados da execução física](evidence/physical.json) separam essa etapa das checagens com SPEF.

O monitor interrompeu três tentativas de rota detalhada, com janelas de 4, 2 e 1 células da grade, entre 9.969.876 e 9.971.248 KiB de RSS agregado, aproximadamente 9,51 GiB. Todas chegaram à primeira iteração de otimização do TritonRoute. Os checkpoints de rota global e acesso aos pinos foram preservados. O GDSII final, o SPEF e a contagem independente de DRC ficaram pendentes.

As referências de TOPS e potência comercial vêm dos valores solicitados. Os números do Hailo pressupõem que 2,5 W se aplica a ambos os modos nas condições de pico. As áreas comerciais e as fronteiras exatas de consumo são desconhecidas para essa comparação. [Hailo-10H](https://hailo.ai/products/ai-accelerators/hailo-10h-ai-accelerator/) · [Axelera Metis](https://axelera.ai/metis-ai-platform)

O cálculo contabiliza um MAC como duas operações. O pico ideal por tile é `512 × f` em INT8, `1024 × f` em INT4/E8M0 denso e `2048 × f` equivalente denso em 2:4, com `f` em Hz. A densidade usa o die inteiro, incluindo áreas de SRAM, margens e roteamento. As projeções da v4 usam o clock de 227,27 MHz e a mesma potência vectorless de 18,38 mW para todos os modos. O OpenSTA avisou que a propagação dessa atividade padrão não convergiu. Os números de eficiência da v4 são provisórios e a comparação com a eficiência comercial segue aberta. O script `physical/measure.py` só preenche o campo pós-rota com SPEF e uma medição de potência no mesmo ponto de clock com setup e hold fechados.

### Orçamento de placa

O modelo usa quatro tiles, 150 mW para NoC e DMA, 250 mW para host embutido, 250 mW de base para PHY e 200 mW de base para LPDDR5. Acrescenta 20 pJ por bit externo transferido e usa 88% de eficiência dos reguladores. O teto de interface é 32 GB/s. O throughput é limitado pelos ciclos simulados, pela largura de banda e pela potência de entrada. Cada GB/s de tráfego soma 160 mW nas cargas, antes dos reguladores. São hipóteses de dimensionamento para um endpoint de 2,45 W, com margem de 50 mW até 2,5 W. O modelo cobre a carga GEMM usada na tabela, inclui leitura e escrita dos resultados INT32 e atribui uma verba de consumo ao host. As atividades e a potência efetiva de PHY, DRAM e host dependem da placa.

Mesmo se os quatro tiles consumissem 0 W, o orçamento reservaria 1,306 W nas cargas para transferência, o suficiente para 8,16 GB/s. Com 44,52 operações equivalentes por byte no GEMM 2:4, isso limitaria o sistema a 0,363 TOPS e cerca de 0,15 TOPS/W. A intensidade desse programa e o custo assumido da LPDDR5 limitam a comparação antes de considerar a eficiência do núcleo.

Com a potência preliminar de roteamento global, a projeção da malha para esse GEMM esparso é **0,303 TOPS equivalentes a 2,29 W**, ou **0,133 TOPS/W**. A placa é um modelo de orçamento, com frequência e consumo de núcleo estimados e ciclos e bytes vindos do Verilator.

## Reprodução e auditoria

Use Rust 1.85+, Docker, NumPy, scikit-learn e ONNX. A imagem abaixo contém o Verilator. O script gera o mesmo MLP da v3 quando não se passa `--digits-dir`.

```bash
docker build -t vexim-tcu-h100 -f benchmarks/vexim-tcu-h100/Dockerfile .
python3 -m pip install numpy==2.3.5 scikit-learn==1.8.0 onnx==1.19.0
bench=benchmarks/vexim-tcu-v4
build=build/vexim-tcu-v4
python3 "$bench/run.py" "$build"
```

Os [contadores da execução](evidence/simulation.json) incluem o SHA-256 do ONNX, os resultados numéricos e as métricas por modelo.

Cada diretório de operação guarda matrizes de entrada, comandos `VXM4`, saída RTL e contadores. `VXM4` contém magic de quatro bytes, oito palavras LE de 32 bits (M, N, K útil, K com padding, modo, bloco, expoente de saída com sinal e número de frames), quatro listas de beats por frame e a referência INT32 row-major. As listas começam com sua contagem LE de 32 bits. Cada beat tem endereço LE de 16 bits, banco de 8 bits e 16 bytes de SRAM. O simulador rejeita divergência com a referência ou diferenças entre beats de ingresso e multicast.

```bash
orfs=/workspace/asic-orfs
git clone https://github.com/The-OpenROAD-Project/OpenROAD-flow-scripts.git "$orfs"
git -C "$orfs" checkout 8ba54e723175036fbe1a3541c7a1141cfc4f83b9
export ORFS_IMAGE=openroad/orfs@sha256:581c019dc97bfd0a5fe3f71cfbf3f6781c9922c48e0c2e6c341a1c178ec1ef43
export ORFS_THREADS=1
python3 "$bench/physical/prepare.py" "$build/asap7" --orfs "$orfs"
tile=$(realpath "$build/asap7/tile")
"$bench/physical/run.sh" "$orfs" "$tile/config.mk" grt
"$bench/physical/route.sh" "$orfs" "$tile/config.mk"
"$bench/physical/mesh.sh" "$orfs" "$build/asap7"
"$bench/physical/audit.sh" "$orfs" "$tile/config.mk"
python3 "$bench/physical/measure.py" "$build" --require-clean
```

Um observador no contêiner amostra a soma de RSS a cada 250 ms e interrompe o estágio acima de 9,5 GiB. A soma pode contar páginas compartilhadas mais de uma vez e a amostragem pode perder picos menores que o intervalo. O limite separado de endereço virtual é 16 GiB, pois o alocador reserva intervalos alinhados de 1 GiB sem ocupar toda a RAM correspondente. A síntese da malha mapeia os links DMA e resolve as quatro instâncias do tile usando a sua netlist ASAP7 já mapeada. A auditoria de fechamento distingue DRC do roteador, DRC do GDS com KLayout e STA com SPEF. O ASAP7 é preditivo e as SRAMs FakeRAM têm LEF e Liberty, com interior ausente do GDS. [ASAP7 em ORFS](https://github.com/The-OpenROAD-Project/OpenROAD-flow-scripts/tree/8ba54e723175036fbe1a3541c7a1141cfc4f83b9/flow/platforms/asap7)
