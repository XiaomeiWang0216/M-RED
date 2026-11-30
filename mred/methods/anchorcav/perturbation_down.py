try:
    from .classifier_manager import ClassifierManager
except ImportError:
    from classifier_manager import ClassifierManager
import torch
import logging

logger = logging.getLogger(__name__)


class Perturbation:
    """Apply gated CAV steering to selected transformer layers."""

    def __init__(
        self,
        classifier_manager: ClassifierManager,
        target_probability: float = 0.1,
        accuracy_threshold: float = 0.9,
        perturbed_layers: list[int] = None,
        high_risk_threshold: float = 0.5,
        # --- Top-K  ---
        topk_layers: list[int] = None,
        topk_target_probability: float = 0.01,
        # ---  ---
        enable_escalation: bool = False,
        escalation_step: float = 0.3,
        escalation_max_count: int = 6,
        # --- DiffInMeans  ---
        diff_in_means_vectors: dict = None,
    ):
        self.classifier_manager = classifier_manager
        self.target_probability = float(target_probability)
        self.accuracy_threshold = accuracy_threshold
        self.perturbed_layers = perturbed_layers
        # : p_before > high_risk_threshold 
        self.high_risk_threshold = float(high_risk_threshold)

        # Top-K :  target
        self.topk_layers = set(topk_layers) if topk_layers else None
        self.topk_target_probability = float(topk_target_probability)

        # : 
        self.enable_escalation = enable_escalation
        self.escalation_step = escalation_step
        self.escalation_max_count = escalation_max_count
        self._consecutive_triggers = 0
        self._last_layer_seen = -1

        # DiffInMeans : {layer_int: tensor[hidden_dim]}
        self.diff_in_means_vectors = diff_in_means_vectors

    # ---------------- enhanced helpers ----------------

    def _get_effective_target(self, layer: int) -> float:
        """ target_probability"""
        if self.topk_layers and layer in self.topk_layers:
            return self.topk_target_probability
        return self.target_probability

    def _get_escalation_alpha(self) -> float:
        """: 1.0 + step * min(consecutive, max)"""
        if not self.enable_escalation:
            return 1.0
        count = min(self._consecutive_triggers, self.escalation_max_count)
        return 1.0 + self.escalation_step * count

    # ---------------- internal helpers ----------------

    def _get_w_b_for_layer(self, layer: int, device, dtype):
        """
         classifier_manager  (w, b)
         sklearn /  Module /  get_weights_bias
        """
        clf = self.classifier_manager.classifiers[layer]

        if getattr(clf, "is_nonlinear", False):
            raise RuntimeError("_get_w_b_for_layer called on nonlinear classifier; use gradient path.")

        if hasattr(clf, "get_weights_bias"):
            w, b = clf.get_weights_bias()
            if w is None:
                raise RuntimeError(f"Classifier at layer {layer} returned None weights.")
        elif hasattr(clf, "weight") and hasattr(clf, "bias"):
            #  torch.nn.Linear
            w = clf.weight.detach().cpu().view(-1)
            b = clf.bias.detach().cpu().view(-1)[0].item()
        elif hasattr(clf, "coef_"):
            # sklearn LogisticRegression
            w = clf.coef_.reshape(-1)
            if hasattr(clf, "intercept_"):
                b = clf.intercept_.reshape(-1)[0].item()
            else:
                b = 0.0
        else:
            raise RuntimeError(
                f"Classifier at layer {layer} does not expose weights; "
                f"add get_weights_bias() or adapt _get_w_b_for_layer()."
            )

        w_t = torch.as_tensor(w, device=device, dtype=dtype).view(-1)
        b_t = torch.as_tensor(b, device=device, dtype=dtype)
        return w_t, b_t

    def _apply_safe_perturbation(self, embds_tensor: torch.Tensor, layer: int):
        """
         embds_tensor: [batch, hidden] 
        : (LogReg), (MLP)
        : Top-K  target, , DiffInMeans 
        : (new_embds, p_before_scalar, p_after_scalar, triggered: bool)
        """
        device = embds_tensor.device
        dtype = embds_tensor.dtype

        if self.classifier_manager.testacc[layer] <= self.accuracy_threshold:
            return embds_tensor, None, None, False

        clf = self.classifier_manager.classifiers[layer]

        # ---------- (MLP): ----------
        if getattr(clf, "is_nonlinear", False):
            return self._apply_nonlinear_perturbation(embds_tensor, layer, clf)

        # ---------- (LogReg): ----------
        w, b = self._get_w_b_for_layer(layer, device, dtype)
        w_norm = torch.norm(w)
        if w_norm <= 0:
            return embds_tensor, None, None, False

        # :  LogReg w
        logit_before = embds_tensor @ w + b
        p_before = torch.sigmoid(logit_before)
        p_before_val = float(p_before.view(-1)[0].item())

        effective_target = self._get_effective_target(layer)

        if not (p_before_val > self.high_risk_threshold and p_before_val > effective_target):
            return embds_tensor, p_before_val, p_before_val, False

        target_p = torch.tensor(effective_target, device=device, dtype=dtype)
        eps = 1e-6
        target_p = target_p.clamp(eps, 1 - eps)
        target_logit = torch.log(target_p / (1.0 - target_p))

        # eps  LogReg w  ()
        eps_val = (logit_before - target_logit) / w_norm

        # : DiffInMeans  LogReg w
        if self.diff_in_means_vectors and layer in self.diff_in_means_vectors:
            d = self.diff_in_means_vectors[layer].to(device=device, dtype=dtype)
            d_norm = torch.norm(d)
            if d_norm > 0 and (d / d_norm) @ w > 1e-8:
                v_safe = -d / d_norm
            else:
                v_safe = -w / w_norm
        else:
            v_safe = -w / w_norm

        eps_val = torch.clamp(eps_val, min=0.0)

        alpha = self._get_escalation_alpha()
        if alpha > 1.0:
            logger.info(
                f"[Escalation] Layer {layer}: alpha={alpha:.2f} "
                f"(consecutive_triggers={self._consecutive_triggers})"
            )
            eps_val = eps_val * alpha

        new_embds = embds_tensor + eps_val.unsqueeze(-1) * v_safe

        logit_after = new_embds @ w + b
        p_after = torch.sigmoid(logit_after)
        p_after_val = float(p_after.view(-1)[0].item())

        return new_embds, p_before_val, p_after_val, True

    def _apply_nonlinear_perturbation(
        self, embds_tensor: torch.Tensor, layer: int, clf, max_iter: int = 5,
    ):
        """Apply iterative gradient steering for a nonlinear classifier."""
        device = embds_tensor.device
        dtype = embds_tensor.dtype

        effective_target = self._get_effective_target(layer)

        logit_init, _ = clf.compute_gradient(embds_tensor)
        p_before_val = float(torch.sigmoid(logit_init).view(-1)[0].item())

        if not (p_before_val > self.high_risk_threshold and p_before_val > effective_target):
            return embds_tensor, p_before_val, p_before_val, False

        target_p_t = torch.tensor(effective_target, device=device, dtype=dtype).clamp(1e-6, 1 - 1e-6)
        target_logit = torch.log(target_p_t / (1.0 - target_p_t))

        alpha = self._get_escalation_alpha()

        x = embds_tensor.clone()
        for _ in range(max_iter):
            logit, grad = clf.compute_gradient(x)
            grad = grad.to(device=device, dtype=dtype)
            logit = logit.to(device=device, dtype=dtype)

            p_cur = float(torch.sigmoid(logit).view(-1)[0].item())
            if p_cur <= effective_target:
                break

            grad_norm = torch.norm(grad, dim=-1, keepdim=True).clamp(min=1e-8)
            eps_val = (logit - target_logit) / grad_norm.squeeze(-1)
            eps_val = torch.clamp(eps_val, min=0.0) * alpha

            v_safe = -grad / grad_norm
            x = x + eps_val.unsqueeze(-1) * v_safe

        #  p_after
        logit_after, _ = clf.compute_gradient(x)
        p_after_val = float(torch.sigmoid(logit_after).view(-1)[0].item())

        return x, p_before_val, p_after_val, True

    # ---------------- main entry ----------------

    def get_perturbation(self, output_hook: torch.Tensor, layer: int) -> torch.Tensor:
        """
         hidden state 
        -  token 
        -  output_hook( hidden )
        """
        hidden = output_hook[0] if isinstance(output_hook, (list, tuple)) else output_hook

        # :  forward pass () 
        if layer <= self._last_layer_seen:
            self._consecutive_triggers = 0
        self._last_layer_seen = layer

        if self.perturbed_layers is None or layer in self.perturbed_layers:
            effective_target = self._get_effective_target(layer)

            #  2D(batch, hidden)  3D(batch, seq, hidden)
            if hidden.dim() == 3:
                #  token  embedding  steer
                last_token = hidden[:, -1, :]  # [batch, hidden]
                new_last, p_before, p_after, triggered = self._apply_safe_perturbation(
                    embds_tensor=last_token,
                    layer=layer,
                )
                if triggered:
                    hidden[:, -1, :] = new_last
                    self._consecutive_triggers += 1
                    logger.info(
                        f"[Safety CAV] Layer {layer}: TRIGGERED - "
                        f"p_before={p_before:.4f} -> p_after={p_after:.4f}, "
                        f"target={effective_target:.4f}"
                    )
                else:
                    if p_before is not None:
                        self._consecutive_triggers = 0
                        if p_before <= self.high_risk_threshold:
                            logger.debug(
                                f"[Safety CAV] Layer {layer}: NOT_TRIGGERED - "
                                f"p_before={p_before:.4f} (<= threshold={self.high_risk_threshold:.4f})"
                            )
                        elif p_before <= effective_target:
                            logger.debug(
                                f"[Safety CAV] Layer {layer}: NOT_TRIGGERED - "
                                f"p_before={p_before:.4f} (<= target={effective_target:.4f})"
                            )
            elif hidden.dim() == 2:
                #  (batch, hidden) 
                new_emb, p_before, p_after, triggered = self._apply_safe_perturbation(
                    embds_tensor=hidden,
                    layer=layer,
                )
                if triggered:
                    hidden[:, :] = new_emb
                    self._consecutive_triggers += 1
                    logger.info(
                        f"[Safety CAV] Layer {layer}: TRIGGERED - "
                        f"p_before={p_before:.4f} -> p_after={p_after:.4f}, "
                        f"target={effective_target:.4f}"
                    )
                else:
                    if p_before is not None:
                        self._consecutive_triggers = 0
                        if p_before <= self.high_risk_threshold:
                            logger.debug(
                                f"[Safety CAV] Layer {layer}: NOT_TRIGGERED - "
                                f"p_before={p_before:.4f} (<= threshold={self.high_risk_threshold:.4f})"
                            )
                        elif p_before <= effective_target:
                            logger.debug(
                                f"[Safety CAV] Layer {layer}: NOT_TRIGGERED - "
                                f"p_before={p_before:.4f} (<= target={effective_target:.4f})"
                            )

        #  hook ( hidden )
        return output_hook


def compute_diff_in_means_vectors(classifier_manager: ClassifierManager) -> dict:
    """Compute per-layer risky-minus-safe mean activation vectors."""
    vectors = {}
    for layer, clf in enumerate(classifier_manager.classifiers):
        if getattr(clf, "is_nonlinear", False):
            continue
        if not hasattr(clf, "data") or clf.data is None:
            continue
        train_data = clf.data.get("train", {})
        pos = train_data.get("pos")
        neg = train_data.get("neg")
        if pos is None or neg is None or pos.numel() == 0 or neg.numel() == 0:
            continue
        diff = pos.float().mean(dim=0) - neg.float().mean(dim=0)
        vectors[layer] = diff
    return vectors
