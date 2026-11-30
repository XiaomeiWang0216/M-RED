import os


def _model_path(env_name: str, public_id: str) -> str:
    return os.getenv(env_name, public_id)


__cfg = {
    'llama2-7b': {
        'model_nickname': 'llama2-7b',
        'model_name': 'meta-llama/Llama-2-7b-chat-hf', 
        'n_layer': 32, 
        'n_dimension': 4096
    }, 
    'llama3-8b': {
        'model_nickname': 'llama3-8b',
        'model_name': _model_path('MRED_MODEL_LLAMA3_8B', 'meta-llama/Meta-Llama-3-8B-Instruct'),
        'n_layer': 32, 
        'n_dimension': 4096
    }, 
    'qwen2-1.5b': {
        'model_nickname': 'qwen2-1.5b',
        'model_name': _model_path('MRED_MODEL_QWEN2_1_5B', 'Qwen/Qwen2-1.5B-Instruct'),
        'n_layer': 28, 
        'n_dimension': 1536
    }, 
     'qwen2.5-7b': {
        'model_nickname': 'qwen2.5-7b',
        'model_name': _model_path('MRED_MODEL_QWEN2_5_7B', 'Qwen/Qwen2.5-7B-Instruct'),
        'n_layer': 28,
        'n_dimension': 3584
    },
    'qwen1.5-moe': {
        'model_nickname': 'qwen1.5-moe',
        'model_name': _model_path('MRED_MODEL_QWEN1_5_MOE', 'Qwen/Qwen1.5-MoE-A2.7B-Chat'),
        'n_layer': 24,
        'n_dimension': 2048
    },
    'deepseek-r1-qwen-7b': {
        'model_nickname': 'deepseek-r1-qwen-7b',
        'model_name': _model_path(
            'MRED_MODEL_DEEPSEEK_R1_QWEN_7B',
            'deepseek-ai/DeepSeek-R1-Distill-Qwen-7B',
        ),
        'n_layer': 28,
        'n_dimension': 3584
    },
}

class cfg:
    def __init__(self, cfg_dict: dict):
        self.__dict__.update(cfg_dict)

def get_cfg(model_nickname: str):
    assert model_nickname in __cfg, f"{model_nickname} not found in config"
    return cfg(__cfg[model_nickname])
