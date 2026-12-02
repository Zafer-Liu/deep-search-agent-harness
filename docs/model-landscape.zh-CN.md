# 开源深度研究智能体（Open Deep Research Agents）

[English](model-landscape.md) · **简体中文** · [项目首页](../README.zh-CN.md)

Deep Search Agent Harness 的模型端点可配置。本仓库的本机部署通过 vLLM 使用 [Ai2 DR-Tulu2-4B](https://huggingface.co/allenai/DR-Tulu2-4B)。下列项目各有自己的研究模型或工作流，并不代表它们都能直接替换进本 Harness。

## Ai2 评测：专项 Agent 组内排名

数据来自 [Ai2《DR Tulu 2》技术报告表 1](https://allenai.org/papers/dr-tulu2#page=9)，随 [2026 年 12 月的发布](https://allenai.org/blog/dr-tulu2)公开。这里仅列原表的 **Open Deep Research agents** 分组。训练和评测由 Ai2 完成，不是本仓库的实测结果。

**DR-Tulu2-4B 在专项组 10 项基准中有 9 项领先，均分 49.3。** 它比 Tongyi-DR 的最强报告配置高 **9.7 分**。唯一例外是固定语料的 **BrowseComp-Plus**，带摘要器的 Tongyi-DR 得分 **53.6**，DR-Tulu2-4B 得分 **53.1**。

表中按每个检查点得分最高的配置排列；数值为 10 项基准的均分。破折号表示报告未列出该配置。

| 排位 | 智能体 / 模型 | 参数规模 | 不加摘要器 | 加摘要器 |
| ---: | --- | --- | ---: | ---: |
| 1 | [DR-Tulu2-4B · Ai2](https://huggingface.co/allenai/DR-Tulu2-4B) | 4B | **49.3** | — |
| 2 | [Tongyi-DR · 阿里通义](https://github.com/Alibaba-NLP/DeepResearch) | 30B-A3B | 34.9 | **39.6** |
| 3 | [QUEST-35B-RL · OSU NLP Group](https://huggingface.co/osunlp/QUEST-35B-RL) | 35B-A3B | 36.0 | **39.0** |
| 4 | [ABSeeker-4B · PolarSeeker](https://huggingface.co/PolarSeeker/ABSeeker-4B-RL) | 4B | 24.2 | **35.9** |
| 5 | [QUEST-4B · OSU NLP Group](https://huggingface.co/osunlp/QUEST-4B) | 4B | 32.4 | **35.4** |
| 6 | [OpenResearcher · TIGER-AI-Lab](https://github.com/TIGER-AI-Lab/OpenResearcher) | 30B-A3B | **31.5** | — |
| 7 | [LiteResearcher-4B](https://wanli-lee.github.io/LiteResearcher/) | 4B | 23.3 | **31.1** |
| 8 | [QUEST-30B-RL · OSU NLP Group](https://huggingface.co/osunlp/QUEST-30B-RL) | 30B-A3B | 28.9 | **30.9** |

- **DR-Tulu2-4B** 用终端工具直接读取页面，不额外调用网页摘要模型。Ai2 训练时使用 128K token 上下文，每条训练轨迹最多 150 次工具调用。这不是本 Harness 每次请求的时延或调用次数承诺。
- **Tongyi DeepResearch** 发布了 [30B-A3B 研究模型](https://huggingface.co/Alibaba-NLP/Tongyi-DeepResearch-30B-A3B)。在 Ai2 的加摘要器配置中，另一个 Qwen3-30B-A3B-Instruct 模型先总结访问的页面，再交给主 Agent。
- **QUEST** 用合成任务训练研究 Agent，提供[多个规模的检查点](https://github.com/OSU-NLP-Group/QUEST)。**ABSeeker** 研究长程搜索中的步骤贡献分配；**OpenResearcher** 提供长程研究轨迹生成流程；**LiteResearcher** 关注小型研究模型的强化学习训练。

## 大型开放权重模型：原论文的另一个分组

| Ai2 对照模型 | 配置 | 均分 | DR-Tulu2-4B 相对差值 |
| --- | --- | ---: | ---: |
| [NVIDIA Nemotron 3 Super](https://huggingface.co/nvidia/NVIDIA-Nemotron-3-Super-120B-A12B-BF16) | MoE，总 120B / 激活 12B | 40.8 | +8.5 |
| [Qwen3.5-397B-A17B](https://huggingface.co/Qwen/Qwen3.5-397B-A17B) | MoE，总 397B / 激活 17B | 50.2 | −0.9 |

Nemotron 的总参数量约为 DR-Tulu2-4B 的 30 倍，但 Ai2 将它归入 **Large open-weight models**，不能把 40.8 分写成专项 Agent 组的第二名。总参数量、激活参数量和推理成本也不是同一指标。

## 如何解读

- 9 项基准使用 Serper 搜索和 Jina 读取网页；BrowseComp-Plus 用 BM25 检索固定语料。均分为 10 项得分的平均值，其中 DeepResearch Bench II 使用报告评分标准。
- 分数反映对应的模型、工具和运行配置。这是 Ai2 的一次评测，不是持续更新的全行业榜单，也不代表本仓库默认联网配置的得分。
- 若想了解开源研究工作流，还可参考 [GPT Researcher](https://github.com/assafelovic/gpt-researcher) 和 LangChain 已归档的 [Open Deep Research](https://github.com/langchain-ai/open_deep_research)。这两个工作流未纳入上表排名。

更换模型端点或检索后端的方法见[部署指南](deployment.zh-CN.md)。
