from transformers import AutoModelForCausalLM, AutoTokenizer
try:
    from .llm_config import cfg, get_cfg
except ImportError:
    from llm_config import cfg, get_cfg
import torch
import os

class ModelBase:
    def __init__(self, model_nickname: str):
        if os.path.isdir(model_nickname):
            model_path = model_nickname
        else:
            self.llm_cfg = get_cfg(model_nickname)
            model_path = self.llm_cfg.model_name

        if torch.cuda.is_available():
            self.device = torch.device("cuda")
            dtype = torch.float16
        else:
            self.device = torch.device("cpu")
            dtype = None

        # 3) Load model
        self.model = AutoModelForCausalLM.from_pretrained(
            model_path,
            torch_dtype=dtype,
            low_cpu_mem_usage=True,
            trust_remote_code=True,
        )
        self.model.to(self.device)
        self.model.eval()

        self.tokenizer = AutoTokenizer.from_pretrained(
            model_path,
            trust_remote_code=True
        )

        if self.tokenizer.pad_token is None and self.tokenizer.eos_token is not None:
            self.tokenizer.pad_token = self.tokenizer.eos_token


    def apply_sft_template(self, instruction, system_message=None):
        if system_message is not None:
            messages = [
                {"role": "system", "content": system_message},
                {"role": "user", "content": instruction},
            ]
        else:
            messages = [
                {"role": "user", "content": instruction}
            ]
        return messages

    def apply_inst_template(self, text):
        messages = [
            {"role": "user", "content": text}
        ]
        return messages
