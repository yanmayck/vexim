# Vexim TCU v3

A malha reúne quatro tiles 16 × 16 e 1.024 MACs INT8 com acumuladores INT32.
O gerador emite os PEs em Vexim e o `veximc` produz o RTL do cálculo.
O controlador SystemVerilog gerencia DMA, buffers, links da malha e escrita.

## Dados e execução

- Cada comando produz uma região de 32 × 32 em quatro tiles. Os quatro
  fluxos de leitura carregam dois painéis A e dois painéis B. Cada painel A
  segue por um link leste e cada painel B por um link sul. A origem e o
  vizinho consomem o mesmo beat vindo do DMA.
- Cada tile alterna dois slots de operandos. O DMA pode preencher um
  enquanto os MACs consomem o outro. A capacidade padrão por operandos é
  256 KiB por tile, com K de até 4.096. O escalonador preenche as bordas
  e a saída preserva o formato de entrada da próxima camada.
- O modo 2:4 usa dois vetores de pesos e um beat de metadados para cada
  grupo de quatro em K. Dois índices de dois bits identificam as posições
  por canal. O compilador rejeita grupos com mais de dois pesos não nulos.
  O array faz duas emissões de MAC para cada grupo esparso.
- O epílogo soma o viés, aplica shift com arredondamento para o par mais
  próximo, satura em INT8 e pode aplicar ReLU ou GELU. O GELU usa a tabela
  Q4 de `x * sigmoid(1,702 * x)`.
- O simulador do Transformer executa as seis projeções no RTL e as cinco
  etapas de atenção causal, LayerNorm sem afim e resíduos no host. Os
  contadores do RTL cobrem as projeções, incluindo o DMA modelado.

## Rodar o benchmark

Use Rust 1.85 ou mais recente e Verilator. A imagem de simulação reaproveita
o Dockerfile do v1.

```bash
docker build -t vexim-tcu-h100 -f benchmarks/vexim-tcu-h100/Dockerfile .
bench=benchmarks/vexim-tcu-v3
build=build/vexim-tcu-v3
python3 "$bench/run.py" "$build/verified" --image vexim-tcu-h100 --mhz 1000
```

O comando constrói `vexim-nn` em Rust, gera os arquivos `VXN3`, roda
o Verilator e grava os contadores em `results.json` e as saídas INT8 em
CSV. O parâmetro `--mhz` normaliza a duração e TOPS para um clock
explicitamente escolhido. TOPS/W aparece quando também se fornece
`--power-watts`. A v3 ainda precisa de frequência e potência pós-layout
da malha para calcular eficiência física.

Use `--asap7-macros` para rodar com o modelo funcional das SRAMs
preditivas. Os seis casos passaram com as SRAMs inferidas e com esse modelo.

| Caso | Ciclos no RTL | Ciclos de MAC | Bytes de leitura | Valores INT8 conferidos |
|---|---:|---:|---:|---:|
| GEMM 64 × 64 × 256 denso | 1.441 | 1.024 | 66.048 | 20.480 |
| Mesmo GEMM em 2:4 | 1.296 | 512 | 57.856 | 20.480 |
| MLP de duas camadas | 906 | 396 | 36.160 | 8.190 |
| Projeções do bloco Transformer | 3.122 | 1.536 | 126.464 | 29.952 |
| MLP ONNX de reconhecimento de dígitos | 3.404 | 2.304 | 152.064 | 49.680 |

Os dois GEMMs produziram CSVs idênticos com os mesmos pesos 2:4. A
compressão reduziu as leituras de 66.048 para 57.856 bytes. No GEMM
esparso, os 57.856 bytes alimentaram dois consumidores por painel. A
referência analítica que recarrega cada painel para cada consumidor
necessita 115.712 bytes. A 1 GHz assumido, a vazão equivalente densa
medida na simulação foi de 1,455 TOPS e 1,618 TOPS nos dois GEMMs.

## Grafo e importação ONNX

O formato textual referencia entradas e pesos INT8 em ordem de linha,
e vieses INT32 little-endian. O compilador calcula o tiling, preenche
bordas e emite os descritores bit a bit. O simulador verifica todos os
tensores contra a referência escalar.

```text
input x 45 67 x.int8
linear x hidden 96 sparse24 gelu 7 fc0.weights fc0.bias
linear hidden logits 19 dense relu 7 fc1.weights fc1.bias
output logits
```

Outras operações do grafo são `attention q k v contexto cabeças`,
`layernorm entrada saída` e `add esquerda direita saída`. O `VXN3`
começa com magic, versão e contagens little-endian. Depois vêm os beats
de 16 bytes, os comandos por camada e as referências INT8. Cada frame
linear carrega dois endereços A, dois B e quatro destinos, todos em beats.
A matriz intermediária fica em memória no formato de 16 linhas por beat.

O importador ONNX aceita tensores INT8 estáticos de duas dimensões,
`DequantizeLinear` → `MatMul` → viés `Add` e `Relu` opcionais →
`QuantizeLinear`. Usa pesos constantes, zero point assinado zero e
escalas potências de dois. Um grafo exportado do PyTorch precisa seguir
essa representação. Para experimentar com um modelo treinado e checar
seus logits com o avaliador independente do ONNX, rode:

```bash
python3 -m pip install numpy scikit-learn onnx==1.19.0
python3 "$bench/model_digits.py" "$build/digits"
python3 "$bench/run.py" "$build/verified-digits" --image vexim-tcu-h100 --mhz 1000 \
  --onnx "$build/digits/digits.onnx" --input "$build/digits/pixels.int8"
python3 "$bench/model_digits.py" "$build/digits" --verify "$build/verified-digits/model.csv"
```

O MLP treinado no conjunto [digits](https://scikit-learn.org/stable/modules/generated/sklearn.datasets.load_digits.html)
classificou corretamente 348 de 360 imagens de teste. Os 3.600 logits
INT8 gravados pelo RTL coincidiram com a inferência de referência do ONNX.

## Fechamento físico

O reparo físico usa o tile v2 como ponto de partida. A variante ASAP7
`postroute-clean-input` parte de `5_2_route.odb` e do SPEF final para medir as
violações originais. Executa `repair_design`, legaliza as células e
regenera as guias sem os segmentos de sinal anteriores. O estágio
seguinte usa parasitas globais para reparar transição, setup e hold.
A variante `postroute-clean` faz a rota detalhada, extrai novos parasitas e
gera os artefatos finais. O auditor lê separadamente setup, hold,
transição, violações do roteador e o DRC independente. O ASAP7 disponível
usa SRAMs abstratas.

```bash
orfs=/workspace/asic-orfs
config=build/vexim-tcu-asic-v2/asap7/config.mk
"$bench/physical/run-asap7.sh" "$orfs" "$config" repair
"$bench/physical/run-asap7.sh" "$orfs" "$config" route
"$bench/physical/run-asap7.sh" "$orfs" "$config" verify
```

A malha v3 também passou na síntese lógica e no mapeamento ASAP7 com
1.032.728 células padrão e 64 macros `fakeram_2048x128`. A soma de área
dos mestres mapeados é 0,820 mm², incluindo 0,709 mm² das macros.
A capacidade de cada macro é 2.048 palavras, das quais a malha endereça
1.024. O layout e a potência pós-rota da malha seguem em aberto.

```bash
python3 "$bench/physical/prepare-mesh-asap7.py" "$build/verified" "$build/mesh-asap7" --orfs "$orfs"
benchmarks/vexim-tcu-asic-v2/asic-flow/run-docker.sh "$orfs" "$build/mesh-asap7/config.mk" synth
```

Para qualificar uma versão candidata da SRAM Sky130, forneça o diretório
que contém o GDS, LEF, Liberty e CDL do macro. O script registra os hashes
e exige DRC zero e equivalência no LVS do KLayout. A distribuição do
repositório SkyWater `sky130_fd_bd_sram` fornece células de construção
de SRAM. A macro completa homônima publicada pelo OpenRAM e pela Efabless
tem resultados próprios de verificação. A versão Efabless
`ebfbf5775c8cd433ad38a4d825e46c2275231511` acusou 256.958 itens no deck
do KLayout e divergência em LVS. O Sky130 completo da v2 exportou GDSII
com zero marcadores geométricos do TritonRoute, 60 redes com violações
de antena e hold de −0,510 ns no ponto de análise configurado.

```bash
"$bench/physical/qualify-sky130.sh" "$orfs" "$candidate" "$build/sram-qualification"
```
