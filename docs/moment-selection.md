# Seleção de momentos por threshold

O pipeline atual usa [signal fusion e duração adaptativa](signal-fusion.md) por
defeito. A política estatística abaixo propõe picos por sinal; o ClipScore final
combina evidências calibradas e qualidade dos limites. `fusion.enabled=false`
mantém o caminho clássico com janelas fixas.

A quantidade automática resulta dos picos que passam o critério. Não existe
uma quota de oito clips nem um número a preencher. Pode haver zero ou muitos
candidatos, conforme o sinal e o contexto pedido.

## Política `mean_stddev`, versão 1

Para heatmap YouTube e energia de áudio normalizada, `moment_detectors.rs`
calcula a mean e a population standard deviation do intervalo analisado.
Cada valor pesa pela duração que representa, incluindo bins cortados nas margens.

```text
threshold = mean + standardDeviationMultiplier × standardDeviation
```

O multiplier inicial é `1.0`. Um valor maior exige picos mais invulgares;
um valor menor permite mais candidatos. O contraste mínimo inicial é `0.02`
na escala 0–1. Sinal vazio, plano ou abaixo desse contraste não gera candidatos.

O detector agrupa plateaus num pico, aceita máximos locais iguais ou superiores
ao threshold e maiores que os vizinhos, cria janelas com o contexto pedido,
ordena por intensidade e remove sobreposições. Devolve o resultado sem uma quota.

O detector de atividade do chat Twitch mantém a sua regra baseada em atividade,
reações e participantes. Esta política estatística aplica-se aos sinais numéricos
de heatmap e áudio; não converte contagens de mensagens em qualidade editorial.

```json
{
  "duration": 45,
  "beforePeak": 30,
  "detection": {
    "method": "mean_stddev",
    "version": 1,
    "standardDeviationMultiplier": 1.0,
    "minimumContrast": 0.02
  }
}
```

A UI expõe o rigor e a CLI aceita `--threshold-multiplier`. `detectionReport`
guarda versão, parâmetros, mean, standard deviation, contraste, threshold e
número de amostras. Acompanha a análise, o export e o manifest de produção.
O motivo de cada pico regista a intensidade e o threshold.

`maxMoments` continua aceite como limite explícito em pedidos antigos/CLI, mas
não tem valor por defeito e não é enviado pela UI. A fila admite até 1000
intervalos por trabalho como proteção técnica; isso não é uma meta de clips
nem um corte silencioso do detector.

## Como afinar

Guardar os candidatos com o sinal e os parâmetros que os produziram. Rever os
cortes e distinguir aprovados, rejeitados e ainda não revistos. Comparar depois
os falsos positivos e os momentos perdidos com diferentes multipliers, usando
vários vídeos. Uma mudança na fórmula deve receber outra versão da política.
Ainda não existe aprendizagem automática a partir das escolhas de revisão.

Um threshold relativo dá um critério comparável, mas não garante uma quantidade
semelhante em todos os vídeos. A forma/resolução do gráfico e a duração dos
cortes alteram o resultado. O heatmap não é uma percentagem de qualidade ou de
espectadores: um pico pode ser uma passagem interessante ou confusa. Os cortes
continuam a precisar de revisão de contexto e desfecho.

Sem chat original acessível, produzir o clip sem chat. Nunca usar mensagens
reconstruídas como substituto visual. As legendas estão ligadas por defeito para
todas as fontes, com a palavra ativa a amarelo; o idioma segue o perfil escolhido.
