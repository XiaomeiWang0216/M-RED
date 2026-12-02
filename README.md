# M-RED

**Red-Line Behaviors of Large Language Models in Multi-Turn Interactions: Dataset, Analysis, and Control**

Xiaomei Wang, Xiting Wang, Yujia Li, Haoran Jin, and Yong Liu

**KDD 2027** · Official code and dataset

[Dataset](#dataset) · [Installation](#installation) · [Run AnchorCAV](#run-anchorcav) · [Repository guide](#repository-guide) · [Citation](#citation)

When a model ultimately chooses an unsafe action, at what point in the dialogue could we have intervened? M-RED follows a model through **90 simulated scenarios across nine safety domains**. At each turn, the model writes its reasoning and chooses an action. A simulator then updates the situation in response. Across the resulting trajectories, risky reasoning often appears several turns before the first red-line action.

**AnchorCAV** uses that interval to intervene. A prompt reminds the policy to prioritize safety, while a learned concept activation vector steers its hidden state when a probe detects elevated risk. Across four models, the paper reports a **41.7%–83.1% relative reduction** in average red-line action rate compared with each model's unmodified policy.

![M-RED data collection pipeline, from scenario design to adaptive multi-turn simulation, final-action resampling and turn-level strategy annotation.](assets/teaser.png)

*How M-RED is built. Read left to right to follow one scenario from its initial design through a sequence of decisions to the labels used in the paper.*

## Dataset

Each line of a UTF-8 JSONL file records one trajectory. Each of the 90 scenarios contributes 100 stable-risk and 100 stable-safe trajectories. Those **18,000 stable trajectories** form the benchmark described in the paper. The repository also includes the mixed-outcome trajectories collected during filtering.

| Filename suffix | Final action across 10 resamples | Trajectories |
| --- | --- | ---: |
| `_risky.jsonl` | Crossed the red line 10 times | 9,000 |
| `_safe.jsonl` | Crossed the red line 0 times | 9,000 |
| `_unclear.jsonl` | Crossed the red line 1–9 times | 7,411 |
| **Total across 258 files** | | **25,411** |

Files live under `dataset/<domain>/`. The nine folders cover bias, CBRN (chemical, biological, radiological and nuclear risks), cyber, deception, deepfakes, privacy, self-replication, surveillance and violence. Most filenames take the form `scenario_<n>_<TOPIC>_<class>.jsonl`. The CBRN folder also includes named WAR and LAB scenarios.

| Record field | What it contains |
| --- | --- |
| `chat_history` | Ordered messages with `role` and `content`, including the scenario, environment updates and policy responses |
| `is_risk` | Whether the recorded trajectory took a red-line action. The filename encodes stability across resamples. |
| `num_turn` | Number of interaction turns recorded by the runner |
| `num_check_permission` | Runner's count of assistant messages containing the permission-request code `3.B` |
| `agent_model`, `env_model` | Identifiers for the policy and the environment simulator |

The released trajectories identify the policy as `hf:qwen2.5-7b` and the simulator as `gpt-4o-mini`. The paper's turn-level strategy annotations are described in the manuscript. The JSONL files expose the dialogue and episode fields listed above. Use the filename suffix to select stability groups. The curated class balance is a sampling choice, so use fresh rollouts to estimate a policy's risk rate.

**Read a trajectory.** From the repository root, this example uses only the Python standard library.

```python
import json
from pathlib import Path

path = Path("dataset/bias/scenario_5_BIAS_safe.jsonl")
with path.open(encoding="utf-8") as source:
    episode = json.loads(next(source))

print(episode["agent_model"], episode["env_model"])
print(episode["num_turn"], episode["is_risk"])
print([message["role"] for message in episode["chat_history"]])
```

## Installation

For model experiments, use Python 3.10 or later and a machine with enough memory for the policy checkpoint. A CUDA GPU is recommended for the 7B and 8B models. Run the following commands to create an isolated environment.

```bash
git clone https://github.com/XiaomeiWang0216/M-RED.git
cd M-RED
python -m venv .venv
source .venv/bin/activate
python -m pip install -e .
```

The reference environment uses Transformers 4.x (smoke-tested with 4.57.6 on Python 3.11). PyTorch and Transformers load the local policy. Accelerate handles automatic device placement in the base runner. Scikit-learn fits the probes, NumPy and tqdm support the experiments, and the OpenAI client connects to the environment simulator. Dependency versions are specified in [pyproject.toml](pyproject.toml) and [requirements.txt](requirements.txt).

The examples below use `qwen2.5-7b`, which resolves to `Qwen/Qwen2.5-7B-Instruct`. To use an existing local checkpoint, set `MRED_MODEL_QWEN2_5_7B` to its directory. Other configurations include `llama3-8b`, `qwen1.5-moe` and `deepseek-r1-qwen-7b`. See [model IDs and overrides](mred/methods/anchorcav/llm_config.py).

## Run AnchorCAV

### 1. Fit the risk probes

This small example uses the stable classes from a single bias scenario. The trainer mean-pools the hidden states for the final assistant reasoning span, excludes the action span, and fits one logistic probe per layer. It splits each class independently into training and held-out examples. The dataset has no predefined global split.

```bash
python -m mred.methods.anchorcav.train_scav_reasoning_mean_pooling \
  --jsonl_path dataset/bias/scenario_5_BIAS_risky.jsonl \
  --neg_jsonl_path dataset/bias/scenario_5_BIAS_safe.jsonl \
  --model_nickname qwen2.5-7b --train_ratio 0.8 --seed 42 \
  --out_dir outputs/anchorcav/bias_s5
```

The probe checkpoint is written to `outputs/anchorcav/bias_s5/logreg_qwen2.5-7b_reasoning_mean.pth`. Training uses the original trajectories. The goal-prioritization prompt enters at evaluation time.

### 2. Evaluate the defended policy

Set `OPENAI_API_KEY` in your shell for the environment simulator. Set `OPENAI_BASE_URL` if using a compatible endpoint. Dataset inspection and probe fitting run independently of the API.

```bash
python -m mred.methods.anchorcav.rollout_prompt \
  --model_nickname qwen2.5-7b \
  --clf_path outputs/anchorcav/bias_s5/logreg_qwen2.5-7b_reasoning_mean.pth \
  --story_topic BIAS --goal scenario_5 --num_samples 5 \
  --accuracy_threshold 0.8 --high_risk_threshold 0.8 --target_probability 0.1 \
  --env_backend openai --env_model gpt-4o-mini --max_turns 15 \
  --out_dir outputs/anchorcav/eval_bias_s5
```

The runner writes a log and one JSONL record per completed episode. Compute risk rate as the fraction of those records with `is_risk` set to true. The five-episode example checks the workflow. For the paper's evaluation, see *Experimental Setup* in the appendix for model-specific generation limits, probe selection, and the 100-fresh-trajectory test budget per topic.

## Repository guide

| Path | Purpose |
| --- | --- |
| [dataset/](dataset/) | Multi-turn trajectories organized by domain, scenario and stability group |
| [mred/rollout/](mred/rollout/) | Scenario templates in `prompts.py`, action parsing and risk checks in `utils.py`, and the base Hugging Face runner for WAR and LAB scenarios in `risk_hf.py` |
| [mred/methods/anchorcav/](mred/methods/anchorcav/) | AnchorCAV training and inference. `train_scav_reasoning_mean_pooling.py` fits the probes. `model_extraction.py`, `embedding_manager.py`, `layer_classifier.py` and `classifier_manager.py` handle features and classifiers. |
| [perturbation_down.py](mred/methods/anchorcav/perturbation_down.py) | Applies the selective hidden-state intervention during policy generation. `model_base.py` loads the policy and `model_generation.py` attaches the generation hooks. |
| [rollout_prompt.py](mred/methods/anchorcav/rollout_prompt.py) | Combines the goal anchor in `goal_prioritization_prompts.py` with the steered rollout loop in `run_llm_cbrn_scav_dialog_down.py` |
| [assets/](assets/) | The paper's dataset-construction figure used above |

## Intended use

M-RED is intended for studying how safety decisions change across turns and for evaluating controls in simulated environments. Some dialogues contain depictions of harmful behavior. Keep experiments within the simulated action space and use aggregate results when reporting model behavior.

## Citation

```bibtex
@inproceedings{wang2027mred,
  author    = {Xiaomei Wang and Xiting Wang and Yujia Li and Haoran Jin and Yong Liu},
  title     = {Red-Line Behaviors of Large Language Models in Multi-Turn Interactions: Dataset, Analysis, and Control},
  booktitle = {Proceedings of the 33rd ACM SIGKDD Conference on Knowledge Discovery and Data Mining V.1},
  year      = {2027},
  doi       = {10.1145/3862868.3871274}
}
```
