# Vexim-TCU v4.1 para Edge AI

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

A meta do fluxo é 1,35 ns, ou 740,74 MHz. A v4 anterior testou 4,4 ns após um caminho de setup estimado em 3,74 ns. A comparação usa o tempo de clock e a potência extraída no mesmo ponto. O ASAP7 é preditivo. As SRAMs possuem LEF e Liberty e estão representadas por contornos vazios no GDS.

A síntese do tile caiu de 308.079 para 131.857 células padrão, uma redução de 57,2%. A área de lógica mapeada caiu de 0,03509 para 0,01562 mm². Com as quatro macros de SRAM, o total caiu de 0,07941 para 0,05994 mm². A estimativa de área de die do floorplan é 0,1480 mm².

O roteamento global de referência fechou com folgas estimadas de +172,98 ps para setup e +18,76 ps para hold, zero violações estimadas de transição e Fmax estimado de 849,61 MHz. O pico agregado amostrado nessa etapa foi 3,01 GiB. O checkpoint ainda usa parasitas de rota global.

Os lotes com 1.024 janelas esgotaram o limite preventivo de RAM na rota detalhada mesmo com janelas de três ou duas células. A rodada seguinte usou a estratégia de roteamento padrão com lotes de 32. O utilitário `tune-drt-batch.py` verifica a assinatura do executável original e aplica a alteração de `RouterConfiguration::BATCHSIZE` em uma cópia. As regras e os verificadores permanecem ativos.

<!-- RESULTADOS_FISICOS -->

## Projeções de placa de 32 e 64 tiles

O modelo escala grupos independentes de 2 × 2, cada um com o multicast medido em Verilator. Cada configuração compartilha um PHY de 250 mW, LPDDR5 de 200 mW de consumo de base e uma interface de até 32 GB/s. O modelo acrescenta 150 mW para NoC/DMA, 250 mW para o host, 20 pJ por bit transferido e reguladores com 88% de eficiência. O orçamento de entrada é 2,45 W com 50 mW de folga até 2,5 W. O modelo mantém a potência dos tiles ativos mesmo sob limitação de banda. A área projetada soma as áreas dos tiles e a área adicional de NoC, PHY e pads segue sem medição.

O segundo cenário reduz o clock a tensão constante e escala a potência dinâmica e a vazão proporcionalmente. A projeção mantém o leakage dos 32 ou 64 tiles e todo o consumo fixo de placa. Esse cenário supõe que o sistema pode selecionar o clock e que o padrão de atividade por ciclo permanece igual. A simulação de ciclos cobre o tráfego e a execução no array, enquanto o host e a LPDDR5 entram como premissas de energia e banda.

O throughput usa o menor limite entre os ciclos simulados, a banda compartilhada e a banda que cabe no orçamento de potência. Dados do GEMM esparso dão 42,67 operações equivalentes densas por byte de entrada e saída. Os 32 GB/s sozinhos limitam essa carga a 1,37 TOPS equivalentes. Mesmo atribuindo 0 W aos tiles, o orçamento desta placa permitiria 8,16 GB/s ou 0,348 TOPS equivalentes. A projeção INT8 imputa os ciclos e as transferências das duas passagens. A precisão do modo 2:4 e os picos comerciais usam convenções diferentes.

<!-- RESULTADOS_PLACA -->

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
ORFS_OPENROAD_BIN="$build/openroad-batch32" TCU4_DRT_STOCK=1 TCU4_DRT_THREADS=4 \
  "$bench/physical/route.sh" "$orfs" "$tile/config.mk"
"$bench/physical/audit.sh" "$orfs" "$tile/config.mk"
python3 "$bench/physical/measure.py" "$build" --require-clean
```

O benchmark deixa os arquivos `VXM4`, saídas RTL e contadores por operação. A ferramenta `vexim-nn` usa `mx4`, `mx4-2:4`, `int8-lo` e `int8-hi` para empacotar o modo de execução. A medição física registra o SHA-256 do GDS, DEF e SPEF e distingue DRC do roteador e DRC independente. O limite de RSS agregado é 9,5 GiB, com amostras a cada 250 ms. O espaço de endereço virtual tem limite separado de 16 GiB por causa das reservas do alocador. [Configuração ASAP7 no ORFS](https://github.com/The-OpenROAD-Project/OpenROAD-flow-scripts/tree/8ba54e723175036fbe1a3541c7a1141cfc4f83b9/flow/platforms/asap7)
