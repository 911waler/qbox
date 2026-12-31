"""Complex optical response near a transparent or reflecting limit."""
import unittest
import numpy as np
from qbox.postprocess.optics_plot import compute_quantity


class OpticalPrecisionTests(unittest.TestCase):
    def test_weak_absorption_keeps_small_components(self):
        energy = np.array([1., 2., 3.])
        real = np.tile([4., -4., 1.], (3, 1))
        imag = np.broadcast_to(np.array([1e-3, 1e-8, 1e-12])[:, None], real.shape)
        z = np.sqrt(real + 1j*imag)
        for kind, expected in (("kappa", z.imag), ("n", z.real),
                               ("alpha", 2*energy[:, None]*z.imag/197.3269804593*1e7),
                               ("absorptance", -np.expm1(-2*energy[:, None]*z.imag/197.3269804593))):
            with self.subTest(kind=kind):
                actual = compute_quantity(kind, energy, real, imag, 1.)[0]
                np.testing.assert_allclose(actual, expected, atol=0, rtol=1e-7)

    def test_tiny_optical_depth(self):
        # For epsilon=2i, the positive extinction coefficient is exactly 1.
        got = compute_quantity("absorptance", np.array([1e-8]), np.zeros((1, 3)),
                               np.full((1, 3), 2.), 1e-8)[0]
        np.testing.assert_allclose(got, 2e-16/197.3269804593, atol=0, rtol=1e-7)
