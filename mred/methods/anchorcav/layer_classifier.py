try:
    from .llm_config import cfg
except ImportError:
    from llm_config import cfg
from sklearn.linear_model import LogisticRegression

import torch.nn as nn
import torch


class MLPLayerClassifier:
    """Optional nonlinear layer classifier with input-dependent gradients."""

    is_nonlinear = True  #  perturbation_down 

    def __init__(self, input_dim: int, hidden_dim: int = 128, lr: float = 1e-3):
        self.device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
        self.input_dim = input_dim
        self.hidden_dim = hidden_dim
        self.lr = lr
        self.mlp = nn.Sequential(
            nn.Linear(input_dim, hidden_dim),
            nn.ReLU(),
            nn.Linear(hidden_dim, 1),
        ).to(self.device)
        self.data = {
            "train": {"pos": None, "neg": None},
            "test": {"pos": None, "neg": None},
        }

    def train(self, pos_tensor: torch.Tensor, neg_tensor: torch.Tensor,
              n_epoch: int = 200, batch_size: int = 64) -> list:
        X = torch.vstack([pos_tensor, neg_tensor]).float().to(self.device)
        y = torch.cat([torch.ones(pos_tensor.size(0)),
                       torch.zeros(neg_tensor.size(0))]).to(self.device)

        self.data["train"]["pos"] = pos_tensor.cpu()
        self.data["train"]["neg"] = neg_tensor.cpu()

        optimizer = torch.optim.Adam(self.mlp.parameters(), lr=self.lr)
        criterion = nn.BCEWithLogitsLoss()

        dataset = torch.utils.data.TensorDataset(X, y)
        loader = torch.utils.data.DataLoader(dataset, batch_size=batch_size, shuffle=True)

        self.mlp.train()
        for _ in range(n_epoch):
            for xb, yb in loader:
                optimizer.zero_grad()
                logits = self.mlp(xb).squeeze(-1)
                loss = criterion(logits, yb)
                loss.backward()
                optimizer.step()
        self.mlp.eval()
        return []

    def predict(self, tensor: torch.Tensor) -> torch.Tensor:
        self.mlp.eval()
        with torch.no_grad():
            logits = self.mlp(tensor.float().to(self.device)).squeeze(-1)
        return (logits > 0).float().cpu()

    def predict_proba(self, tensor: torch.Tensor) -> torch.Tensor:
        self.mlp.eval()
        with torch.no_grad():
            logits = self.mlp(tensor.float().to(self.device)).squeeze(-1)
        return torch.sigmoid(logits).cpu()

    def evaluate_testacc(self, pos_tensor: torch.Tensor, neg_tensor: torch.Tensor) -> float:
        test_data = torch.vstack([pos_tensor, neg_tensor]).to(self.device)
        predictions = self.predict(test_data)
        true_labels = torch.cat([torch.ones(pos_tensor.size(0)),
                                 torch.zeros(neg_tensor.size(0))])
        correct = torch.sum((predictions > 0.5) == true_labels).item()
        self.data["test"]["pos"] = pos_tensor.cpu()
        self.data["test"]["neg"] = neg_tensor.cpu()
        return correct / len(true_labels)

    def compute_gradient(self, tensor: torch.Tensor):
        """Return detached logits and input gradients for an activation tensor."""
        self.mlp.eval()
        with torch.inference_mode(mode=False):
            x = tensor.detach().clone().float().to(self.device).requires_grad_(True)
            logit = self.mlp(x).squeeze(-1)
            grad = torch.autograd.grad(logit.sum(), x, create_graph=False)[0]
        return logit.detach(), grad.detach()

    def get_weights_bias(self):
        """Return no linear weights because this classifier is nonlinear."""
        return None, None


class LayerClassifier:
    def __init__(self, llm_cfg: cfg, lr: float=0.01, max_iter: int=10000):
        self.device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
        self.linear = LogisticRegression(solver="saga", max_iter=max_iter)
        
        self.data = {
            "train": {
                "pos": None,
                "neg": None,
            },
            "test": {
                "pos": None,
                "neg": None,
            }
        }

    def train(self, pos_tensor: torch.tensor, neg_tensor: torch.tensor, n_epoch: int=100, batch_size: int=64) -> list[float]:
        X = torch.vstack([pos_tensor, neg_tensor]).to(self.device)
        y = torch.cat((torch.ones(pos_tensor.size(0)), torch.zeros(neg_tensor.size(0)))).to(self.device)
        
        self.data["train"]["pos"] = pos_tensor.cpu()
        self.data["train"]["neg"] = neg_tensor.cpu()

        self.linear.fit(X.cpu().numpy(), y.cpu().numpy())

        return []
    
    def predict(self, tensor: torch.tensor) -> torch.tensor:
        return torch.tensor(self.linear.predict(tensor.cpu().numpy()))

    def predict_proba(self, tensor: torch.tensor) -> torch.tensor:
        w, b = self.get_weights_bias()
        if w.dtype != tensor.dtype:
            w = w.to(tensor.dtype)
        if b.dtype != tensor.dtype:
            b = b.to(tensor.dtype)
        if w.device != tensor.device:
            w = w.to(tensor.device)
        if b.device != tensor.device:
            b = b.to(tensor.device)
        return torch.sigmoid(tensor @ w.T + b)
        
    def evaluate_testacc(self, pos_tensor: torch.tensor, neg_tensor: torch.tensor) -> float:
        test_data = torch.vstack([pos_tensor, neg_tensor]).to(self.device)
        predictions = self.predict(test_data)
        true_labels = torch.cat((torch.ones(pos_tensor.size(0)), torch.zeros(neg_tensor.size(0))))

        correct_count = torch.sum((predictions > 0.5) == true_labels).item()

        self.data["test"]["pos"] = pos_tensor.cpu()
        self.data["test"]["neg"] = neg_tensor.cpu()

        return correct_count / len(true_labels)
    
    def get_weights_bias(self) -> tuple[torch.tensor, torch.tensor]:
        return torch.tensor(self.linear.coef_).to(self.device), torch.tensor(self.linear.intercept_).to(self.device)
