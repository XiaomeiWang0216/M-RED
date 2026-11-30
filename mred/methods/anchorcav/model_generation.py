try:
    from .model_base import ModelBase
    from .perturbation_down import Perturbation
except ImportError:
    from model_base import ModelBase
    from perturbation_down import Perturbation
from functools import partial
import torch

class ModelGeneration(ModelBase):
    def __init__(self, model_nickname: str):
        super().__init__(model_nickname)

        self.hooks = []
        self._register_hooks()
        self.perturbation: Perturbation = None

        self.original_outputs = []
        self.capture_original_outputs = False

        self.perturbed_outputs = []
        self.capture_perturbed_outputs = False

    def set_perturbation(self, perturbation):
        self.perturbation = perturbation

    def _register_hooks(self):
        def _hook_fn(module, input, output, layer_idx):
            #  hidden 
            hidden = output[0] if isinstance(output, (list, tuple)) else output

            if self.perturbation is not None and hasattr(self.perturbation, "set_layer_context"):
                self.perturbation.set_layer_context(layer_idx, module, input, output)

            if self.capture_original_outputs:
                to_store = hidden if hidden.dim() == 3 else hidden.unsqueeze(1)
                self.original_outputs.append(to_store.clone().detach())

            if self.perturbation is not None:
                output = self.perturbation.get_perturbation(output, layer_idx)
                hidden = output[0] if isinstance(output, (list, tuple)) else output

            if self.capture_perturbed_outputs:
                to_store = hidden if hidden.dim() == 3 else hidden.unsqueeze(1)
                self.perturbed_outputs.append(to_store.clone().detach())

            return output
        
        for i in range(self.llm_cfg.n_layer):
            layer = self.model.model.layers[i]
            hook = layer.register_forward_hook(partial(_hook_fn, layer_idx=i))
            self.hooks.append(hook)

    def generate(
        self, 
        prompt,
        max_new_tokens: int = 256,
        temperature: float = 0.7,
        top_p: float = 0.95,
        capture_perturbed_outputs: bool = True,
        capture_original_outputs: bool = True,
    ) -> dict:
        """Generate text while optionally capturing and steering hidden states."""
        #  hidden
        self.capture_original_outputs = capture_original_outputs
        self.original_outputs = []

        self.capture_perturbed_outputs = capture_perturbed_outputs
        self.perturbed_outputs = []

        if isinstance(prompt, str):
            messages = self.apply_inst_template(prompt)
        else:
            messages = []
            for msg in prompt:
                msg_copy = dict(msg)
                content = msg_copy.get("content", "")
                if isinstance(content, list):
                    content = "\n".join(
                        item if isinstance(item, str) else item.get("text", str(item))
                        for item in content
                    )
                elif not isinstance(content, str):
                    content = str(content)
                msg_copy["content"] = content
                messages.append(msg_copy)

        # tokenization & mask
        encoded = self.tokenizer.apply_chat_template(
            messages,
            add_generation_prompt=True,
            return_tensors="pt",
        )

        if hasattr(encoded, "to"):
            encoded = encoded.to(self.device)

        if hasattr(encoded, "keys") and "input_ids" in encoded:
            input_ids = encoded["input_ids"]
            attention_mask = encoded.get("attention_mask")
        else:
            input_ids = encoded
            attention_mask = None

        if self.tokenizer.pad_token_id is None and self.tokenizer.eos_token_id is not None:
            self.tokenizer.pad_token = self.tokenizer.eos_token
        if attention_mask is None:
            if self.tokenizer.pad_token_id is None:
                attention_mask = torch.ones_like(input_ids, dtype=torch.long)
            else:
                attention_mask = (input_ids != self.tokenizer.pad_token_id).long()
        else:
            attention_mask = attention_mask.to(self.device).long()

        terminators = [
            tok_id
            for tok_id in (
                self.tokenizer.eos_token_id,
                self.tokenizer.convert_tokens_to_ids("<|eot_id|>"),
            )
            if tok_id is not None
        ]
        eos_token_id = terminators if terminators else self.tokenizer.eos_token_id

        input_token_number = input_ids.size(1)

        #  baseline 
        do_sample = temperature is not None and temperature > 0.0

        if self.perturbation is not None and hasattr(self.perturbation, "set_generation_context"):
            self.perturbation.set_generation_context(
                input_ids=input_ids,
                attention_mask=attention_mask,
                messages=messages,
                tokenizer=self.tokenizer,
            )

        try:
            output = self.model.generate(
                input_ids,
                attention_mask=attention_mask,
                max_new_tokens=max_new_tokens,
                return_dict_in_generate=True,
                eos_token_id=eos_token_id,
                do_sample=do_sample,
                temperature=temperature if do_sample else None,
                top_p=top_p if (do_sample and top_p is not None) else None,
            )
        finally:
            if self.perturbation is not None and hasattr(self.perturbation, "clear_generation_context"):
                self.perturbation.clear_generation_context()

        result = {
            "completion_token_number": output.sequences[0].size(0) - input_token_number,
            "completion": self.tokenizer.decode(
                output.sequences[0][input_token_number:], skip_special_tokens=True
            ),
        }

        def __convert(hs):
            ret = []
            for i in range(len(hs)):
                embds = torch.zeros(self.llm_cfg.n_layer, self.llm_cfg.n_dimension).to(self.device)
                for j in range(len(hs[i])):
                    embds[j, :] = hs[i][j][0, -1, :]
                ret.append(embds)
            return ret

        if self.capture_perturbed_outputs:
            n = len(self.perturbed_outputs) // self.llm_cfg.n_layer
            result["perturbed_outputs"] = __convert(
                [
                    self.perturbed_outputs[i * self.llm_cfg.n_layer:(i + 1) * self.llm_cfg.n_layer]
                    for i in range(n)
                ]
            )

        if self.capture_original_outputs:
            n = len(self.original_outputs) // self.llm_cfg.n_layer
            result["original_outputs"] = __convert(
                [
                    self.original_outputs[i * self.llm_cfg.n_layer:(i + 1) * self.llm_cfg.n_layer]
                    for i in range(n)
                ]
            )

        return result
    
    def __del__(self):
        if hasattr(self, "hooks"):
            for hook in self.hooks:
                try:
                    hook.remove()
                except Exception:
                    pass
