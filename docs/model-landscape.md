# Open Deep Research Agents

**English** · [简体中文](model-landscape.zh-CN.md) · [Project overview](../README.md)

Deep Search Agent Harness connects to a configurable model endpoint. The local deployment in this repository uses [Ai2 DR-Tulu2-4B](https://huggingface.co/allenai/DR-Tulu2-4B) via vLLM. The projects below provide research models or their own workflows; this list is not a compatibility matrix for the harness.

## Ai2’s Open Deep Research agents comparison

The scores below come from [Table 1 of Ai2’s DR Tulu 2 technical report](https://allenai.org/papers/dr-tulu2#page=9), published with the [December 2026 release](https://allenai.org/blog/dr-tulu2). This table uses only the paper’s **Open Deep Research agents** group. Training and evaluation were done by Ai2, not by this repository.

**DR-Tulu2-4B led that group on 9 of 10 benchmarks and averaged 49.3.** Its average was 9.7 points ahead of the strongest reported Tongyi-DR configuration. The exception was **BrowseComp-Plus**, where Tongyi-DR with a summarizer scored **53.6** to DR-Tulu2-4B’s **53.1**.

The rows are sorted by the best reported configuration for each checkpoint. Scores are means across the ten benchmarks. A dash means the paper did not report that configuration.

| Rank | Agent / model | Parameter count | Without added summarizer | With added summarizer |
| ---: | --- | --- | ---: | ---: |
| 1 | [DR-Tulu2-4B · Ai2](https://huggingface.co/allenai/DR-Tulu2-4B) | 4B | **49.3** | — |
| 2 | [Tongyi-DR · Tongyi Lab](https://github.com/Alibaba-NLP/DeepResearch) | 30B-A3B | 34.9 | **39.6** |
| 3 | [QUEST-35B-RL · OSU NLP Group](https://huggingface.co/osunlp/QUEST-35B-RL) | 35B-A3B | 36.0 | **39.0** |
| 4 | [ABSeeker-4B · PolarSeeker](https://huggingface.co/PolarSeeker/ABSeeker-4B-RL) | 4B | 24.2 | **35.9** |
| 5 | [QUEST-4B · OSU NLP Group](https://huggingface.co/osunlp/QUEST-4B) | 4B | 32.4 | **35.4** |
| 6 | [OpenResearcher · TIGER-AI-Lab](https://github.com/TIGER-AI-Lab/OpenResearcher) | 30B-A3B | **31.5** | — |
| 7 | [LiteResearcher-4B](https://wanli-lee.github.io/LiteResearcher/) | 4B | 23.3 | **31.1** |
| 8 | [QUEST-30B-RL · OSU NLP Group](https://huggingface.co/osunlp/QUEST-30B-RL) | 30B-A3B | 28.9 | **30.9** |

- **DR-Tulu2-4B** reads pages through terminal tools rather than adding a separate summarization model. Ai2 used a 128K-token context and up to 150 tool calls per *training* rollout. These settings are not a promise about the latency or tool count of a request in this harness.
- **Tongyi DeepResearch** releases a [30B-A3B research checkpoint](https://huggingface.co/Alibaba-NLP/Tongyi-DeepResearch-30B-A3B). In Ai2’s `+summarizer` setting, a separate Qwen3-30B-A3B-Instruct model summarizes visited pages before the main agent reads them.
- **QUEST** trains research agents with synthetic tasks and releases [multiple checkpoints](https://github.com/OSU-NLP-Group/QUEST). **ABSeeker** studies credit assignment for long-horizon search. **OpenResearcher** publishes a pipeline for generating long-horizon research trajectories, and **LiteResearcher** explores scalable reinforcement learning for smaller research models.

## Large open-weight models: a separate group

| Ai2 baseline | Setup | Mean | DR-Tulu2-4B minus baseline |
| --- | --- | ---: | ---: |
| [NVIDIA Nemotron 3 Super](https://huggingface.co/nvidia/NVIDIA-Nemotron-3-Super-120B-A12B-BF16) | MoE, 120B total / 12B active | 40.8 | +8.5 |
| [Qwen3.5-397B-A17B](https://huggingface.co/Qwen/Qwen3.5-397B-A17B) | MoE, 397B total / 17B active | 50.2 | −0.9 |

Nemotron’s total parameter count is 30 times that of DR-Tulu2-4B, but Ai2 puts it in the **Large open-weight models** group, not second in the specialized-agent ranking. Total size, active parameters, and inference cost are different measurements.

## How to read the comparison

- Nine benchmarks used live web search and page fetching with Serper and Jina. BrowseComp-Plus used BM25 over a fixed corpus. Ai2 averaged the ten benchmark scores, including a rubric-based report score for DeepResearch Bench II.
- A score describes the evaluated model, tools, and run settings together. This is a snapshot of Ai2’s benchmark, not a universal or continuously updated leaderboard, and not a measurement of this repository’s default web-search configuration.
- For related workflow projects, see [GPT Researcher](https://github.com/assafelovic/gpt-researcher) and LangChain’s archived [Open Deep Research](https://github.com/langchain-ai/open_deep_research). They are not ranked in the table above.

For changing the model endpoint or search backend, see the [deployment guide](deployment.md).
