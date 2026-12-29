"""Parameters of the LG M50 21700 cell (NMC811 positive, graphite-SiOx negative), SI units.

From C.-H. Chen et al., "Development of experimental techniques for parameterization of multi-scale
lithium-ion battery models", J. Electrochem. Soc. 167, 080534 (2020); the electrolyte functions are from
A. Nyman et al., Electrochim. Acta 53, 6356 (2008). These are the values and functions the scoring
reference uses. The cell is isothermal at T = 298.15 K, so no temperature dependence is needed.
"""
import numpy as np

# Physical constants
F = 96485.33212          # Faraday constant [C/mol]
R = 8.314462618          # gas constant [J/(mol K)]
T = 298.15               # temperature [K] (isothermal)

# Geometry
L_n = 85.2e-6            # negative electrode thickness [m]
L_s = 12.0e-6            # separator thickness [m]
L_p = 75.6e-6            # positive electrode thickness [m]
electrode_height = 0.065 # [m]
electrode_width = 1.58   # [m]
A = electrode_height * electrode_width   # electrode area [m2] (one electrode pair)
R_n = 5.86e-6            # negative particle radius [m]
R_p = 5.22e-6            # positive particle radius [m]

# Volume fractions
eps_s_n = 0.75           # active material volume fraction, negative
eps_s_p = 0.665          # active material volume fraction, positive
eps_n = 0.25             # porosity (electrolyte volume fraction), negative electrode
eps_sep = 0.47           # porosity, separator
eps_p = 0.335            # porosity, positive electrode
brug_e = 1.5             # Bruggeman exponent for electrolyte transport, every region
brug_s = 0.0             # Bruggeman exponent for electrode conductivity (0 = no correction)

# Solid phase
c_n_max = 33133.0        # maximum lithium concentration, negative [mol/m3]
c_p_max = 63104.0        # maximum lithium concentration, positive [mol/m3]
c_n_0 = 29866.0          # initial lithium concentration, negative [mol/m3]
c_p_0 = 17038.0          # initial lithium concentration, positive [mol/m3]
D_n = 3.3e-14            # particle diffusivity, negative [m2/s]
D_p = 4.0e-15            # particle diffusivity, positive [m2/s]
sigma_n = 215.0          # electrode conductivity, negative [S/m]
sigma_p = 0.18           # electrode conductivity, positive [S/m]
alpha_n = 0.5            # charge transfer coefficient, negative
alpha_p = 0.5            # charge transfer coefficient, positive

# Electrolyte
c_e_0 = 1000.0           # initial electrolyte concentration [mol/m3]
t_plus = 0.2594          # cation transference number
thermodynamic_factor = 1.0

# Cell
V_min = 2.5              # lower voltage cut-off [V]
V_max = 4.2              # upper voltage cut-off [V]
nominal_capacity_Ah = 5.0  # 1C = 5 A


def U_n(sto):
    """Open-circuit potential of the negative electrode [V]; sto = c_s_surf / c_n_max."""
    return (1.9793 * np.exp(-39.3631 * sto) + 0.2482
            - 0.0909 * np.tanh(29.8538 * (sto - 0.1234))
            - 0.04478 * np.tanh(14.9159 * (sto - 0.2769))
            - 0.0205 * np.tanh(30.4444 * (sto - 0.6103)))


def U_p(sto):
    """Open-circuit potential of the positive electrode [V]; sto = c_s_surf / c_p_max."""
    return (-0.8090 * sto + 4.4875
            - 0.0428 * np.tanh(18.5138 * (sto - 0.5542))
            - 17.7326 * np.tanh(15.7890 * (sto - 0.3117))
            + 17.5842 * np.tanh(15.9308 * (sto - 0.3120)))


def j0_n(c_e, c_s_surf):
    """Exchange-current density, negative [A/m2]."""
    return 6.48e-7 * c_e ** 0.5 * c_s_surf ** 0.5 * (c_n_max - c_s_surf) ** 0.5


def j0_p(c_e, c_s_surf):
    """Exchange-current density, positive [A/m2]."""
    return 3.42e-6 * c_e ** 0.5 * c_s_surf ** 0.5 * (c_p_max - c_s_surf) ** 0.5


def kappa_e(c_e):
    """Electrolyte conductivity [S/m] (bulk, before the Bruggeman correction)."""
    x = c_e / 1000.0
    return 0.1297 * x ** 3 - 2.51 * x ** 1.5 + 3.329 * x


def D_e(c_e):
    """Electrolyte diffusivity [m2/s] (bulk, before the Bruggeman correction)."""
    x = c_e / 1000.0
    return 8.794e-11 * x ** 2 - 3.972e-10 * x + 4.862e-10
