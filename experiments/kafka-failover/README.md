# Kafka Failover Test

Three temporary Kafka brokers, a temporary PostgreSQL, and the project's own pipeline, on one computer.
`run.py` breaks the brokers in several ways and counts what became of each message.
[`docs/kafka-failover-test.md`](../../docs/kafka-failover-test.md) has the results and what they mean.

```bash
python3 experiments/kafka-failover/run.py /path/to/enwikivoyage-latest-pages-articles.xml.bz2
```

It needs Docker, Go, Python 3.12 or newer, about 1.5 GB of memory (the limits add up to 3 GB), and a little
over an hour, plus the building. At the end it prints the tables and removes its containers, networks, and image. The numbers of
each run and the logs stay in `.build/results`.

| Option | |
| --- | --- |
| `--runs 1 --only a-kill-leader` | One run of one failure, in about two minutes after the setup |
| `--keep`, then `--reuse` | Keep the containers, and use them again |
| `--report` | Print the tables of the last results |
| `--clean` | Remove everything that `--keep` left |

It is not a part of `make verify`. Nothing is published to the computer's network, and the containers cannot
reach the internet: the feed is made up, and every article is there at a revision above all the edits, so the
pipeline has no reason to ask Wikivoyage.

| File | |
| --- | --- |
| `compose.yaml`, `broker.sh` | The cluster: the settings of `deploy/platform/kafka`, with three copies |
| `driver/` | The feed, the audit, and questions to Kafka. Built with the tag `failover` only |
| `sample.py`, `prepare.py` | A few hundred real articles, loaded as the real commands do |
| `run.py` | The failures and the tables |
