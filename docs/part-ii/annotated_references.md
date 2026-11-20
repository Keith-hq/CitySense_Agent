# Part II — Annotated References

核验日期：2026-11-19。每条英文注释按作业要求写为 200–300 words；其中先概述来源，再说明对 CitySense 的具体设计影响、取舍与适用边界。容量与性能数字均为团队设计假设，不来自以下文献，也不构成已验证结果。

## R1. C4 model — Container and deployment diagrams

Brown, S. (n.d.). *Container diagram*; *Deployment diagram*. C4 model. [Container diagram](https://c4model.com/diagrams/container); [Deployment diagram](https://c4model.com/diagrams/deployment). Accessed 19 November 2026.

### Annotation

The C4 documentation distinguishes applications and data stores from the infrastructure on which their instances run. Container diagrams describe software responsibilities, technology choices, and communication within a system boundary. Deployment diagrams place those instances on runtime nodes for a particular environment, including relevant infrastructure. This distinction helps prevent a diagram of logical boxes from being presented as evidence about runtime capacity or resilience. The source provides a communication method rather than a formula for sizing servers.

For CitySense, we use that distinction to separate two questions: which component owns a user task, and where that component runs during the district pilot. The logical view assigns ordinary status queries, report intake, approval, background investigation, and persistence to named responsibilities. The deployment view places the API, worker, and PostgreSQL instances within an explicit private boundary and identifies the public HTTPS entry and external data providers. Each relationship receives a purpose label so reviewers can follow a citizen request or an operator decision without guessing. We retain a single candidate host as a proposal, but do not infer adequacy from the number of boxes. Our load assumptions, storage calculations, recovery expectations, and PoC thresholds must be documented separately. The diagram also makes the shared host failure visible, preventing container isolation from being mistaken for high availability. We therefore use C4 for reviewable system structure while relying on subsequent measurements and recovery exercises to judge the deployment.

中文用途：分别说明“谁负责业务”与“组件部署在哪里”，并显式暴露单机故障边界；该方法不替代容量估算或压测。

## R2. ReAct — Tool-supported investigation

Yao, S., Zhao, J., Yu, D., Du, N., Shafran, I., Narasimhan, K., & Cao, Y. (2023). *ReAct: Synergizing reasoning and acting in language models*. ICLR 2023. [Conference record](https://openreview.net/forum?id=WE_vluYUL-X); [author-submitted camera-ready paper, arXiv v3](https://arxiv.org/pdf/2210.03629).

### Annotation

ReAct studies language models that alternate reasoning with actions and observations from external environments. Its experiments cover question answering, fact verification, and interactive tasks rather than municipal operations. The paper motivates gathering additional information during a task instead of producing an answer from model memory alone. Its results provide evidence for the studied benchmarks, but they do not establish CitySense accuracy, causal validity, latency, or safety. We treat the approach as a design hypothesis for investigation, not as a validated urban control architecture.

In CitySense, the relevant user problem is an operator needing enough evidence to assess an unusual environmental reading. A bounded investigation can select approved read tools, examine weather and nearby observations, and cite the returned records in a proposed explanation. This preserves the useful adaptive aspect of the original Agent design. However, routine status queries and threshold monitoring have predictable paths, so our design keeps them outside the model loop. We also separate a proposed explanation from an authorized action: an explanation cannot itself approve a work order or public notice. Program code checks tool parameters, access, plan version, and approval state before execution. Investigations have call and time budgets, and missing or stale evidence must produce an explicit uncertainty state. The PoC will compare this design with a fixed evidence template on the same cases, measuring evidence coverage, unsupported claims, completion time, and operator usefulness. Those comparisons determine whether adaptive investigation adds enough value to justify its additional latency and cost.

中文用途：保留受约束的跨域调查能力，并用固定流程基线检验其价值；不将论文基准成绩当作本项目的准确率。

## R3. Building effective agents — Simplicity and bounded autonomy

Anthropic. (2024, December 19). *Building effective agents*. [Official engineering article](https://www.anthropic.com/research/building-effective-agents). Accessed 19 November 2026.

### Annotation

This engineering article distinguishes predefined workflows from agents that choose their own process and tool usage. It recommends starting with a simple solution, evaluating outcomes, and adding complexity when it improves the task. It also discusses the latency and cost tradeoffs of agentic systems, clear tool interfaces, stopping conditions, feedback, and human oversight. These are experience based recommendations rather than a controlled evaluation of our system. The page now notes that its tooling landscape has changed since publication, so we use the architectural reasoning without treating its framework examples as current selection advice.

For CitySense, this supports a narrower allocation of model autonomy. Citizens mainly need reliable status information, a report receipt, and visible progress; operators need evidence and a manageable review queue. We therefore design deterministic paths for these tasks and reserve adaptive tool selection for ambiguous investigations. The model may propose additional evidence collection, but the application owns the state transitions and action permissions. A tool contract describes its inputs, freshness metadata, failure cases, and whether it is read only or requires approval. This reduces ambiguity at the boundary where a language output becomes a program request. The tradeoff is less unrestricted automation and more application code, which we accept to make failures reviewable. Our PoC must still establish whether operators find the resulting proposals useful and whether retries remain within budget. We also record failed investigations rather than silently extending the loop. This article informs those choices, but it cannot justify the proposed host specification, user count, provider quota, or performance targets.

中文用途：围绕市民查询、上报回执和运营审核收敛工作流，只在确有不确定性的调查环节使用有限自主能力。

## R4. NIST AI RMF 1.0 — Risk ownership and evaluation

Tabassi, E. (2023). *Artificial intelligence risk management framework (AI RMF 1.0)*. NIST AI 100-1. National Institute of Standards and Technology. [Publication record](https://www.nist.gov/publications/artificial-intelligence-risk-management-framework-ai-rmf-10); [full framework](https://nvlpubs.nist.gov/nistpubs/ai/NIST.AI.100-1.pdf). DOI: [10.6028/NIST.AI.100-1](https://doi.org/10.6028/NIST.AI.100-1).

### Annotation

The NIST AI RMF is a voluntary, context dependent framework for managing AI risks across the system lifecycle. Its core functions are Govern, Map, Measure, and Manage. It discusses reliability, safety, security, transparency, explainability, privacy, and harmful bias as connected concerns. This gives a useful structure for identifying affected people, assigning responsibilities, evaluating risks, and responding when a system behaves outside its intended use. It is not a certification scheme or a guarantee that applying a checklist makes a particular application safe.

For CitySense, we translate that structure into concrete design records. The risk register names the person responsible for resolving uncertainty about stale observations, unsupported explanations, unauthorized actions, and external service failure. Evidence records retain source, time, and simulation status so an operator can judge the basis of a proposal. The approval interface distinguishes observed facts from model hypotheses and shows exactly which plan version is being authorized. The execution path checks that version again and records an idempotency key and result, making duplicate or unexpected actions easier to investigate. Privacy controls minimize citizen details sent to an external model and limit retained service context. We will test failure and misuse cases alongside normal workflows, and retain a manual handling path when evidence is insufficient. These controls introduce extra review work and do not eliminate operator error. Their effectiveness therefore remains an evaluation question for Part III. The framework guides our questions and accountability, while project specific thresholds and deployment capacity require independent justification and measurement.

中文用途：把抽象的可信 AI 原则转成有责任人、证据、失效处置与验证案例的设计记录；不宣称通过认证或实现零风险。

## Verification and scope notes

- C4 原站的容器图与部署图页面均已实际打开核验。
- OpenReview PDF 当前触发浏览器验证，因此实际阅读了作者提交的 arXiv v3 全文；该版本标明 ICLR 2023 camera-ready。保留会议记录链接便于追溯。
- Anthropic 官方原文已打开；其中关于工具生态变化的提示已在注释中说明。
- NIST 官方出版页及 AI 100-1 全文均已打开；本条明确引用 2023 年的 1.0 版本。
- 英文注释以空格分词计数，统计范围为每个 `### Annotation` 后的两段英文，不含引用条目、标题和中文用途。
