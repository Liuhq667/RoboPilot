import ast
from textwrap import dedent
import unittest

from robopilot.rl_signals import analyze


def evidence(source):
    tree = ast.parse(dedent(source).strip())
    return {(item.category, item.label, item.strength): item.line for item in analyze(tree)}


class SourceSignals(unittest.TestCase):
    def test_custom_clipped_surrogate(self):
        source = """
            import torch
            def loss(new, old, a, epsilon):
                weight = torch.exp(new - old)
                term = weight * a
                clipped = weight.clamp(1 - epsilon, 1 + epsilon) * a
                return -torch.minimum(term, clipped).mean()
        """
        self.assertIn(("algorithm", "PPO", "pattern"), evidence(source))
        for other in (source.replace("new - old", "new"), source.replace("minimum", "maximum"),
                      source.replace("weight * a", "something * a"), source.replace("clamp", "sigmoid")):
            self.assertNotIn(("algorithm", "PPO", "pattern"), evidence(other))

    def test_aliases_and_static_dispatch_do_not_execute(self):
        result = evidence("""
            from stable_baselines3 import PPO as Actor, SAC
            import gymnasium as g
            import torch.nn as nn
            Constructor = Actor
            raise RuntimeError("not executed")
            agent = Constructor("SomePolicy", g.make("private"))
            nn.Linear(2, 3)
        """)
        self.assertEqual(result["framework", "Stable-Baselines3", "call"], 6)
        self.assertEqual(result["algorithm", "PPO", "call"], 6)
        self.assertIn(("algorithm", "SAC", "import"), result)
        self.assertNotIn(("algorithm", "SAC", "call"), result)
        self.assertEqual(result["simulator", "Gymnasium", "call"], 6)
        self.assertIn(("backend", "PyTorch", "call"), result)
        self.assertNotIn("private", repr(result))

    def test_framework_qualified_calls(self):
        cases = (
            ("from ray.rllib.algorithms.ppo import PPOConfig as C\nC().build()", "RLlib", "PPO"),
            ("import stable_baselines3 as s\ns.DQN()", "Stable-Baselines3", "DQN"),
            ("from skrl.agents.torch.sac import SAC\nSAC()", "skrl", "SAC"),
            ("import rsl_rl.algorithms as a\na.PPO()", "RSL-RL", "PPO"),
            ("from tianshou.policy import TD3Policy\nTD3Policy()", "Tianshou", "TD3"),
        )
        for code, framework, algorithm in cases:
            with self.subTest(framework=framework):
                result = evidence(code)
                self.assertIn(("framework", framework, "call"), result)
                self.assertIn(("algorithm", algorithm, "call"), result)

    def test_simulator_and_backend_are_not_rl_frameworks(self):
        result = evidence("""
            import mujoco as sim
            from isaaclab.envs import ManagerBasedRLEnv
            import jax
            import ray
            sim.MjModel.from_xml_path("private")
            jax.jit(run)
        """)
        self.assertIn(("simulator", "MuJoCo", "call"), result)
        self.assertIn(("simulator", "Isaac Lab", "import"), result)
        self.assertIn(("backend", "JAX", "call"), result)
        self.assertFalse(any(k[0] == "framework" for k in result))

    def test_local_names_strings_shadowing_and_unrelated_algorithms(self):
        result = evidence("""
            \"\"\"from stable_baselines3 import PPO\"\"\"
            from .stable_baselines3 import PPO
            import torch as mod
            def run(mod):
                mod.train()
            from stable_baselines3 import SAC
            SAC = get_local_class()
            SAC()
            PPO()
            def train_ars():
                return "model-private-value"
        """)
        self.assertEqual({k[2] for k in result}, {"import"})
        self.assertFalse(any(k[1] in {"PPO", "ARS"} for k in result))

    def test_custom_mirrored_search_structure(self):
        result = evidence("""
            import numpy as backend
            def improve(theta, step, generator):
                noise = generator.normal(size=theta.shape)
                for direction in (-1, 1):
                    sample = theta + direction * step * noise
                    collect(sample)
                rewards = evaluate()
                best = backend.argsort(rewards)
                difference = rewards[best, 0] - rewards[best, 1]
                update = backend.dot(difference, noise)
                theta += step * update
        """)
        self.assertIn(("algorithm", "ARS", "pattern"), result)
        self.assertNotIn(("framework", "ARS", "pattern"), result)

    def test_explicit_symmetric_search_and_unrelated_noise(self):
        code = """
            import numpy as np
            delta = np.random.randn(8)
            a = score(w + delta)
            b = score(w - delta)
            rewards = a - b
            w += delta * rewards / np.std(rewards)
        """
        self.assertIn(("algorithm", "ARS", "pattern"), evidence(code))
        for modified in (code.replace("w - delta", "w + delta"), code.replace("delta * rewards", "external"),
                         code.replace("a - b", "a + b")):
            self.assertNotIn(("algorithm", "ARS", "pattern"), evidence(modified))

    def test_optimal_control_and_population_search(self):
        result = evidence("""
            from scipy.linalg import solve_discrete_are
            from scipy.optimize import differential_evolution as solve
            import numpy as np
            x = solve_discrete_are(a, b, q, r)
            k = np.linalg.solve(m, b.T @ x)
            solve(fn, bounds)
        """)
        self.assertIn(("algorithm", "LQR", "pattern"), result)
        self.assertIn(("algorithm", "差分进化", "call"), result)
        self.assertNotIn(("algorithm", "LQR", "pattern"),
                         evidence("import scipy.linalg as la\nla.solve_continuous_are(a,b,c,d)"))

    def test_distribution_update_requires_ranked_candidates(self):
        code = """
            import numpy as np
            population = gen.normal(mean, scale, size=(100, 4))
            order = np.argsort(score(population))
            elite = population[order[-10:]]
            mean = elite.mean(axis=0)
            scale = np.std(elite, axis=0)
        """
        self.assertIn(("algorithm", "CEM", "pattern"), evidence(code))
        self.assertNotIn(("algorithm", "CEM", "pattern"), evidence(code.replace("np.argsort", "len")))
