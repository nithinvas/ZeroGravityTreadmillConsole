"""Where every threshold the advisor uses comes from.

A suggestion a therapist cannot trace back to a number and a reason is one they
should not act on -- and under the FDA's clinical decision support guidance it
is the difference between decision support and a medical device: the clinician
has to be able to review the basis of a recommendation rather than rely on it.
So every rule names its source here, and the screen shows it.

Where the literature has no validated threshold (there is none for cadence, or
for step-time variability), the rule says so and falls back to "beyond this
patient's own day-to-day variation" instead of inventing one.
"""

from __future__ import annotations

SOURCES: dict[str, dict[str, str]] = {
    "fda-cds": {
        "title": "FDA, Clinical Decision Support Software: guidance (2022; superseded 2026)",
        "url": "https://www.fda.gov/media/109618/download",
        "used_for": "Every suggestion shows its numbers, its rule and its source, so the "
                    "therapist reviews the basis instead of relying on it.",
    },
    "tka-mcid": {
        "title": "MCID and substantial clinical benefit for objective gait metrics after total "
                 "knee arthroplasty, J Arthroplasty (2026)",
        "url": "https://www.arthroplastyjournal.org/article/S0883-5403(26)00326-8/fulltext",
        "used_for": "Step length change of 0.02 m treated as meaningful (anchor-based MCID); "
                    "gait speed MCID 0.067 m/s.",
    },
    "pd-step-length": {
        "title": "Parkinson disease gait MCIDs (step length about 3.6 cm), as cited in Sensors (2025)",
        "url": "https://www.mdpi.com/1424-8220/25/2/581",
        "used_for": "Context: meaningful step-length change is a few centimetres, population-dependent.",
    },
    "sla-mdc": {
        "title": "Lewek & Randall (2011), step length asymmetry minimal detectable change, "
                 "as cited in Front. Bioeng. Biotechnol. (2026)",
        "url": "https://www.frontiersin.org/journals/bioengineering-and-biotechnology/articles/"
               "10.3389/fbioe.2026.2018952/full",
        "used_for": "A change in symmetry ratio under 0.15 may be measurement noise; under 5% "
                    "difference is treated as symmetric.",
    },
    "asym-perception": {
        "title": "Individuals post-stroke do not perceive their spatiotemporal gait asymmetries "
                 "as abnormal, PubMed 25838335",
        "url": "https://pubmed.ncbi.nlm.nih.gov/25838335/",
        "used_for": "Asymmetry around a 1.38-1.5 ratio is what people (and observers) begin "
                    "to notice.",
    },
    "bwstt-30": {
        "title": "Gastrocnemius medialis contractile behavior is preserved during 30% body "
                 "weight supported gait training (PMC7849151)",
        "url": "https://www.ncbi.nlm.nih.gov/pmc/articles/PMC7849151/",
        "used_for": "Gait kinematics appear preserved up to about 30% body weight support.",
    },
    "bwstt-individual": {
        "title": "Body weight-supported treadmill training vs overground training after "
                 "chronic stroke, RCT (PMC4255918)",
        "url": "https://pmc.ncbi.nlm.nih.gov/articles/PMC4255918/",
        "used_for": "Support was reduced when the patient walked independently with kinematics "
                    "approaching normal -- progression is individual, not a fixed schedule.",
    },
    "alterg-increments": {
        "title": "AlterG clinical protocol: Achilles tendon repair (vendor)",
        "url": "https://alterg.com/wp-content/uploads/2018/06/Achilles-Tendon-Repair.pdf",
        "used_for": "Body weight progressed in 1-5% steps; the common 10% step is a clinic "
                    "convention, not an evidence-based rule.",
    },
    "tka-alterg-trial": {
        "title": "Effectiveness of anti-gravity treadmill exercise after total knee "
                 "arthroplasty: RCT protocol (PMC11862769)",
        "url": "https://www.ncbi.nlm.nih.gov/pmc/articles/PMC11862769/",
        "used_for": "About 5% more body weight per session, as far as tolerated.",
    },
    "pwb-compliance": {
        "title": "Compliance with partial weight bearing after lower limb fracture (PMC7214136 "
                 "and related)",
        "url": "https://pmc.ncbi.nlm.nih.gov/articles/PMC7214136",
        "used_for": "Patients frequently exceed prescribed partial weight bearing (compliance as "
                    "low as 37.5%), and self-report overstates adherence -- measured load is "
                    "what to trust.",
    },
    "gait-variability": {
        "title": "Gait variability and fall risk (coefficient of variation), J NeuroEng Rehabil "
                 "2005;2:21",
        "url": "https://jneuroengrehab.biomedcentral.com/articles/10.1186/1743-0003-2-21",
        "used_for": "Higher step-to-step variability is associated with fall risk; no validated "
                    "cut-off exists, so only this patient's own trend is reported.",
    },
    "butterfly-ms": {
        "title": "Kalron & Frid (2015), The 'butterfly diagram': a gait marker for neurological "
                 "and cerebellar impairment in people with multiple sclerosis, J Neurol Sci 358",
        "url": "https://www.researchgate.net/publication/281394941",
        "used_for": "Defines the crossing point's lateral symmetry and its lateral and front/back "
                    "variability; people with MS differ from healthy walkers on all three. Group "
                    "differences only: no per-patient cut-off.",
    },
    "butterfly-amputation": {
        "title": "Centre of pressure during walking after unilateral transfemoral amputation, "
                 "Sci Rep (2022) 12:17501",
        "url": "https://www.nature.com/articles/s41598-022-22254-5",
        "used_for": "Lateral symmetry and lateral variability larger after amputation at every "
                    "speed from 2.0 to 5.5 km/h; both are larger at the slowest speeds, so tests "
                    "are only compared at the same speed.",
    },
    "butterfly-kde-stroke": {
        "title": "Characterizing intersection variability of butterfly diagram in post-stroke "
                 "gait using kernel density estimation, Gait & Posture 76 (2020) 157-161",
        "url": "https://oasis.library.unlv.edu/cgi/viewcontent.cgi?article=1083&context=pt_fac_articles",
        "used_for": "Kernel density of the crossing points shows how spread the hand-overs are; "
                    "its patterns tracked walking speed and leg function after stroke.",
    },
    "butterfly-kde-fallers": {
        "title": "Utilizing kernel density estimation and butterfly diagram to characterize gait "
                 "variability in fallers (2025), PMC12209336",
        "url": "https://www.ncbi.nlm.nih.gov/pmc/articles/PMC12209336/",
        "used_for": "Protocol (self-selected speed, 60 s, first and last 3 steps dropped, about 50 "
                    "crossings, 10 Hz low-pass), the COP symmetry index (L-R)/(L+R), and "
                    "crossings outside the space between the feet seen in fallers.",
    },
    "strides-needed": {
        "title": "Less is more: number of strides required to assess gait variability, Front. "
                 "Aging Neurosci. (2019), PMC6348278",
        "url": "https://www.ncbi.nlm.nih.gov/pmc/articles/PMC6348278/",
        "used_for": "Variability needs more strides than averages; about 50 gait cycles is the "
                    "common recommendation, so fewer than 20 are not reported.",
    },
    "walk-run-gravity": {
        "title": "Kram, Domingo & Ferris (1997), Effect of reduced gravity on the preferred "
                 "walk-run transition speed, J Exp Biol 200:821",
        "url": "https://pubmed.ncbi.nlm.nih.gov/9076966/",
        "used_for": "With less effective gravity people start to jog at a lower speed, so jogging "
                    "is recognised from the deck (no foot down), never from the belt speed.",
    },
}
