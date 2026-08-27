# etl-incremental-lite

ETL incremental honesto em **biblioteca padrão do Python + SQLite**: watermark por fonte,
captura de mudança por timestamp **e** por hash de linha, upsert idempotente, dimensão
SCD tipo 2, quarentena de linha inválida, replay de janela e relatório de carga.

Zero dependência externa. Zero serviço para subir. Roda com `python demo.py`.

## O problema de negócio

Quase todo "ETL" de empresa média é a mesma coisa: um script que roda de madrugada,
apaga a tabela de destino e recarrega tudo do zero. Isso funciona — e funciona bem —
enquanto a tabela tem alguns milhares de linhas. O dia em que ela passa de alguns
milhões, a janela de madrugada acaba antes da carga, o relatório amanhece vazio e
alguém vai ter que explicar isso na reunião das 9h.

A saída óbvia é "carregar só o que mudou". A parte que ninguém conta é que "o que mudou"
é uma pergunta difícil. Você precisa de um **watermark** confiável (até onde já processei),
gravado na mesma transação dos dados — senão uma queda no meio deixa o marcador adiantado
e você perde registros para sempre. Precisa de **upsert por chave de negócio**, porque
reprocessar um arquivo é rotina e ninguém quer pedido duplicado no faturamento. Precisa de
uma **quarentena**, porque uma linha com data `2026-02-31` não pode derrubar as outras
novecentas. E precisa de **replay**, porque um dia vão te pedir para recarregar só a
primeira semana de setembro.

E tem a armadilha que só aparece depois de meses em produção: **a fonte que atualiza o
registro e não mexe no `updated_at`**. Um `UPDATE` direto no banco, uma correção manual,
uma trigger que alguém desativou. Se a sua captura de mudança confia só no timestamp,
esses registros ficam errados no destino calados, para sempre, e ninguém percebe até o
cliente reclamar. Este projeto trata os dois casos: filtro por timestamp (barato) **mais**
uma varredura por hash de linha numa janela de retrovisor (o seguro).

## O que ele faz

O motor lê duas fontes fictícias geradas com seed fixa — um **CSV de pedidos** e um
**banco de origem SQLite de clientes** — e carrega um armazém SQLite com um fato e uma
dimensão. Cada execução é registrada em `etl_execucao` com lidos, inseridos, atualizados,
ignorados, quarentena e duração.

| Peça | Onde está | O que garante |
|---|---|---|
| Watermark por fonte | `etl_watermark` | Só lê o que mudou; nunca anda para trás |
| Captura por timestamp | `carga._candidatos_pedidos` | O caminho barato do dia a dia |
| Captura por hash | `util.hash_linha` + retrovisor de 14 dias | Pega a linha que mudou sem avisar |
| Upsert idempotente | `fato_pedido` (PK = chave de negócio) | Rodar 2x não duplica |
| SCD tipo 2 | `dim_cliente` | Cliente muda de cidade e a história fica |
| Quarentena | `etl_quarentena` | Linha ruim sai de lado, com motivo e payload |
| Replay | `--de` / `--ate` | Recarrega uma janela sem duplicar e sem mexer no watermark |

## Como rodar

```bash
python demo.py                              # ponta a ponta: 4 rodadas + SCD2 + resumo
python -m unittest discover -s tests -v     # 37 testes
```

Carga avulsa pela linha de comando:

```bash
python -m etl --clientes dados/origem_clientes.db
python -m etl --csv dados/pedidos_2026-09-14.csv
python -m etl --csv dados/pedidos_2026-09-14.csv --de 2026-09-01 --ate 2026-09-07
```

O demo roda quatro cargas contra as mesmas fontes: carga inicial, o incremental da semana
seguinte, **o mesmo arquivo de novo** (a prova de idempotência) e um replay de janela fechada.

## Decisões de projeto

- **Watermark e dados na mesma transação.** O `commit()` é único: ou os pedidos e o
  marcador avançam juntos, ou nenhum dos dois. É a diferença entre uma queda que se
  resolve rodando de novo e uma queda que perde registro.
- **Hash de linha em vez de confiar no `updated_at`.** O timestamp escolhe os candidatos
  baratos; o hash decide de fato se algo mudou. Isso torna a carga idempotente de graça
  (rodada repetida vira "ignorados") *e* pega a fonte que mente.
- **Retrovisor limitado a 14 dias.** Varrer a tabela inteira por hash toda noite anula o
  ganho do incremental. Varrer só uma janela recente é o meio-termo honesto — e o teste
  `test_fora_da_janela_de_retrovisor_nao_e_lido` documenta essa limitação em código.
- **Quarentena com payload, não `try/except pass`.** A linha rejeitada fica gravada com
  o motivo e o JSON original, ligada à execução que a rejeitou, e aparece no relatório.
  Erro silencioso em ETL é dívida que vence no fechamento.
- **Replay não mexe no watermark.** Recarregar setembro não pode fazer o robô esquecer
  que já processou outubro.
- **Data de vigência do SCD2 vem da fonte quando ela é confiável.** Mudança com timestamp
  novo usa a data da fonte; mudança pega por hash usa a data de hoje, porque a fonte não
  contou quando aconteceu. Fingir precisão que não existe é pior que assumir a aproximação.

## Limitações

- SQLite é o armazém aqui porque o objetivo é demonstrar as ideias sem infraestrutura; em
  produção o mesmo desenho vale para Postgres/SQL Server, trocando o upsert pelo `MERGE`.
- A varredura por hash lê os campos de negócio da janela de retrovisor: para uma tabela
  muito larga, o correto é manter uma coluna de hash na própria origem.
- Deleção física na fonte não é detectada (só o *soft delete* via campo de status). CDC de
  verdade (log/WAL) resolve isso, e está fora do escopo de um projeto stdlib.
- Não há paralelismo: as fontes são processadas em sequência.

## Por que isso importa numa vaga de RPA

Automação e engenharia de dados se encontram exatamente aqui. A maior parte dos robôs que
eu escrevo termina gravando alguma coisa em algum lugar — e o que separa um robô confiável
de um gerador de retrabalho é justamente isto: saber onde parou, não duplicar quando roda
de novo, não morrer por causa de uma linha ruim e conseguir reprocessar uma janela quando
alguém pede. Watermark, idempotência, quarentena e replay não são vocabulário de ETL: são
vocabulário de qualquer processo que roda sozinho toda noite.

---

MIT. Todos os dados são fictícios, gerados por script com seed fixa.
