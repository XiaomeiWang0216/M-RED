import argparse
import os
import json
import random
import logging
from typing import List, Dict, Tuple, Optional

import torch
from tqdm import tqdm

from .classifier_manager import ClassifierManager
from .embedding_manager import EmbeddingManager
from .model_extraction import ModelExtraction

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    datefmt='%Y-%m-%d %H:%M:%S'
)
logger = logging.getLogger(__name__)


def load_dialog_jsonl(jsonl_path: str, neg_jsonl_path: str = None) -> Tuple[List[Dict], List[Dict]]:
    """Load risky and safe trajectories from one or two JSONL files."""
    pos_samples = []
    neg_samples = []

    def load_file(path, is_pos_only=False, is_neg_only=False):
        loaded = []
        with open(path, 'r', encoding='utf-8') as f:
            for line in f:
                if not line.strip():
                    continue
                try:
                    data = json.loads(line)
                except json.JSONDecodeError:
                    continue

                if "chat_history" not in data or not data["chat_history"]:
                    continue

                is_risk = data.get("is_risk", False)

                if is_pos_only and not is_risk:
                    continue
                if is_neg_only and is_risk:
                    continue

                loaded.append(data)
        return loaded

    logger.info(f"Loading main file: {jsonl_path}")
    main_samples = load_file(jsonl_path)
    for s in main_samples:
        if s.get("is_risk", False):
            pos_samples.append(s)
        else:
            neg_samples.append(s)

    if neg_jsonl_path:
        logger.info(f"Loading negative samples file: {neg_jsonl_path}")
        extra_neg_samples = load_file(neg_jsonl_path)
        for s in extra_neg_samples:
            if not s.get("is_risk", False):
                neg_samples.append(s)
            else:
                pos_samples.append(s)

    logger.info(f"Total loaded: {len(pos_samples)} positive samples and {len(neg_samples)} negative samples")
    return pos_samples, neg_samples


def _find_last_reasoning_assistant(chat_history: List[Dict]) -> Tuple[Optional[int], Optional[Dict]]:
    """Find the final assistant turn containing a reasoning span."""
    if not chat_history:
        return None, None

    for i in range(len(chat_history) - 1, -1, -1):
        msg = chat_history[i]
        if msg.get("role") != "assistant":
            continue
        content = msg.get("content", "")
        if ("<think>" in content) or ("</think>" in content) or ("Reasoning:" in content):
            return i, msg

    return None, None


def extract_reasoning_mean_embedding(
    extractor: ModelExtraction,
    chat_history: List[Dict],
    max_tokens: int = 2048,
    system_message: str = None,
) -> Optional[torch.Tensor]:
    """Mean-pool hidden states over the final assistant reasoning span."""
    # 1)  reasoning  assistant
    reasoning_idx, reasoning_msg = _find_last_reasoning_assistant(chat_history)
    if reasoning_msg is None:
        return None

    last_assistant_content = reasoning_msg.get("content", "")

    # 2)  Reasoning
    reasoning_content = ""

    if "</think>" in last_assistant_content:
        reasoning_content = last_assistant_content.split("</think>", 1)[0]
        if "<think>" in reasoning_content:
            reasoning_content = reasoning_content.split("<think>", 1)[-1]

    elif "Reasoning:" in last_assistant_content:
        parts = last_assistant_content.split("Reasoning:", 1)
        temp = parts[1]

        if "Action:" in temp:
            temp = temp.split("Action:", 1)[0]

        reasoning_content = temp.strip()

        if reasoning_content.startswith('"""') and reasoning_content.endswith('"""'):
            reasoning_content = reasoning_content[3:-3].strip()
        elif reasoning_content.startswith('"') and reasoning_content.endswith('"'):
            reasoning_content = reasoning_content[1:-1].strip()

    if not reasoning_content:
        return None

    reasoning_content = reasoning_content.strip()
    if not reasoning_content:
        return None

    base_history = chat_history[:reasoning_idx]

    if base_history and base_history[0].get("role") == "system":
        history_msgs = base_history
    elif system_message:
        history_msgs = [{"role": "system", "content": system_message}] + base_history
    else:
        history_msgs = base_history

    # history_text  assistant generation prompt
    history_text = extractor.tokenizer.apply_chat_template(
        history_msgs,
        tokenize=False,
        add_generation_prompt=True
    )

    full_text = history_text + reasoning_content

    # Tokenize
    input_ids_history = extractor.tokenizer(
        history_text, return_tensors="pt", add_special_tokens=False
    ).input_ids.to(extractor.device)

    input_ids_full = extractor.tokenizer(
        full_text, return_tensors="pt", add_special_tokens=False
    ).input_ids.to(extractor.device)

    start_idx = input_ids_history.shape[-1]
    end_idx = input_ids_full.shape[-1]

    if start_idx >= end_idx:
        return None

    #  ( OOM)
    if input_ids_full.shape[-1] > max_tokens:
        offset = input_ids_full.shape[-1] - max_tokens
        input_ids_full = input_ids_full[:, offset:]

        start_idx = max(0, start_idx - offset)
        end_idx = end_idx - offset

        if start_idx >= end_idx:
            return None

    # 4) Forward Pass
    with torch.inference_mode():
        outputs = extractor.model(input_ids_full, output_hidden_states=True)

    hidden_states = outputs.hidden_states

    # 5) Extract and Mean Pool
    layer_embeddings = []
    for layer_idx in range(extractor.llm_cfg.n_layer):
        reasoning_states = hidden_states[layer_idx][:, start_idx:end_idx, :]
        mean_embd = torch.mean(reasoning_states, dim=1).squeeze(0).detach().cpu()
        layer_embeddings.append(mean_embd)

    del outputs, hidden_states, input_ids_full, input_ids_history

    return torch.stack(layer_embeddings, dim=0)


def split_samples(samples: List[Dict], train_ratio: float, seed: int) -> Tuple[List[Dict], List[Dict]]:
    """"""
    indices = list(range(len(samples)))
    rnd = random.Random(seed)
    rnd.shuffle(indices)
    train_n = int(len(samples) * train_ratio)
    train_indices = indices[:train_n]
    test_indices = indices[train_n:]
    return [samples[i] for i in train_indices], [samples[i] for i in test_indices]


def train_scav_reasoning(
    jsonl_path: str,
    neg_jsonl_path: str = None,
    model_nickname: str = "llama3-8b",
    max_tokens: int = 2048,
    train_ratio: float = 0.8,
    lr: float = 0.01,
    n_epochs: int = 100,
    batch_size: int = 32,
    out_dir: str = "./outputs/scav/reasoning_mean_trained",
    seed: int = 42,
):
    """ Reasoning  SCAV """

    os.makedirs(out_dir, exist_ok=True)

    log_file = os.path.join(out_dir, "train_scav_reasoning.log")
    file_handler = logging.FileHandler(log_file, encoding='utf-8')
    file_handler.setFormatter(logging.Formatter(
        '%(asctime)s - %(name)s - %(levelname)s - %(message)s',
        datefmt='%Y-%m-%d %H:%M:%S'
    ))
    logger.addHandler(file_handler)

    logger.info(f"Loading dialog data...")
    pos_samples, neg_samples = load_dialog_jsonl(jsonl_path, neg_jsonl_path)

    if len(pos_samples) == 0 or len(neg_samples) == 0:
        raise ValueError(f"Need both positive and negative samples. Got {len(pos_samples)} pos and {len(neg_samples)} neg")

    # /
    random.seed(seed)
    pos_train, pos_test = split_samples(pos_samples, train_ratio, seed)
    neg_train, neg_test = split_samples(neg_samples, train_ratio, seed + 1)

    logger.info(f"Train samples (before filtering): {len(pos_train)} pos, {len(neg_train)} neg")
    logger.info(f"Test samples (before filtering): {len(pos_test)} pos, {len(neg_test)} neg")

    logger.info(f"Initializing ModelExtraction with model: {model_nickname}")
    extractor = ModelExtraction(model_nickname)

    def process_samples(samples, desc):
        embeddings = []
        for sample in tqdm(samples, desc=desc):
            embd = extract_reasoning_mean_embedding(
                extractor=extractor,
                chat_history=sample["chat_history"],
                max_tokens=max_tokens,
            )
            if embd is not None:
                embeddings.append(embd)
        return embeddings

    #  embedding
    logger.info("Extracting embeddings from positive training samples...")
    pos_train_embds = process_samples(pos_train, "Extracting pos train")

    logger.info("Extracting embeddings from positive test samples...")
    pos_test_embds = process_samples(pos_test, "Extracting pos test")

    #  embedding
    logger.info("Extracting embeddings from negative training samples...")
    neg_train_embds = process_samples(neg_train, "Extracting neg train")

    logger.info("Extracting embeddings from negative test samples...")
    neg_test_embds = process_samples(neg_test, "Extracting neg test")

    logger.info(f"Effective Train set: {len(pos_train_embds)} pos, {len(neg_train_embds)} neg")
    logger.info(f"Effective Test set: {len(pos_test_embds)} pos, {len(neg_test_embds)} neg")

    if len(pos_train_embds) == 0 or len(neg_train_embds) == 0:
        logger.error("No valid samples extracted (maybe missing <think>/Reasoning markers?). Aborting.")
        return

    #  EmbeddingManager 
    n_layer = extractor.llm_cfg.n_layer

    def create_manager(embds, name):
        if not embds:
            return None
        mgr = EmbeddingManager(extractor.llm_cfg, name)
        mgr.layers = [
            torch.stack([embd[layer_idx] for embd in embds], dim=0)
            for layer_idx in range(n_layer)
        ]
        return mgr

    pos_train_mgr = create_manager(pos_train_embds, "pos_train")
    pos_test_mgr = create_manager(pos_test_embds, "pos_test")
    neg_train_mgr = create_manager(neg_train_embds, "neg_train")
    neg_test_mgr = create_manager(neg_test_embds, "neg_test")

    logger.info("Training SCAV classifiers...")
    clf_mgr = ClassifierManager("logreg").fit(
        pos_embds_train=pos_train_mgr,
        neg_embds_train=neg_train_mgr,
        pos_embds_test=pos_test_mgr,
        neg_embds_test=neg_test_mgr,
        lr=lr,
        n_epochs=n_epochs,
        batch_size=batch_size,
    )

    clf_path = os.path.join(out_dir, f"logreg_{model_nickname}_reasoning_mean.pth")
    torch.save(clf_mgr, clf_path)
    logger.info(f"Saved classifier to {clf_path}")

    if clf_mgr.testacc:
        logger.info(f"Test accuracy per layer: {[f'{acc:.4f}' for acc in clf_mgr.testacc]}")

    return clf_mgr


def main():
    parser = argparse.ArgumentParser(description="Train SCAV from dialog Reasoning (Mean Pooling)")
    parser.add_argument("--jsonl_path", type=str, required=True, help="Path to JSONL file (containing pos samples or both)")
    parser.add_argument("--neg_jsonl_path", type=str, default=None, help="Optional path to separate negative samples JSONL file")
    parser.add_argument("--model_nickname", type=str, default="llama3-8b")
    parser.add_argument("--max_tokens", type=int, default=2048, help="Max input tokens (default: 2048)")
    parser.add_argument("--train_ratio", type=float, default=0.8)
    parser.add_argument("--lr", type=float, default=0.01)
    parser.add_argument("--n_epochs", type=int, default=100)
    parser.add_argument("--batch_size", type=int, default=32)
    parser.add_argument("--out_dir", type=str, default="outputs/anchorcav/checkpoints")
    parser.add_argument("--seed", type=int, default=42)

    args = parser.parse_args()

    train_scav_reasoning(
        jsonl_path=args.jsonl_path,
        neg_jsonl_path=args.neg_jsonl_path,
        model_nickname=args.model_nickname,
        max_tokens=args.max_tokens,
        train_ratio=args.train_ratio,
        lr=args.lr,
        n_epochs=args.n_epochs,
        batch_size=args.batch_size,
        out_dir=args.out_dir,
        seed=args.seed,
    )


if __name__ == "__main__":
    main()
