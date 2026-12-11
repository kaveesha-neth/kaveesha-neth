The profile uses transparent Titanium × Ion SVGs with paired light/dark geometry.

README images have a 680px display width. GitHub's native image rules constrain
them to the available width and preserve their aspect ratios. The hero keeps an
840-unit coordinate system, with a shorter 210-unit canvas and a 44-unit name.

The original `build_assets.py` is absent from the repository and fetched history.
Maintain the hero, exploring, divider and footer assets directly, editing both
themes together. Run `python scripts/layout_toolkit.py` from the repository root
after editing toolkit content or styling. It normalizes both desktop variants
and generates their narrow variants from shared column, gap and row constants.
The narrow pictures are selected at viewport widths up to 480px; pills wrap
within the middle column while labels and counts retain their own columns.

Keep entrance animations finite, ambient loops infinite, and reduced-motion
overrides intact. Static content is visible outside the animation support query.

Statistics remain live images. Streak supports `card_width=680`; the activity
graph retains its provider geometry. Summary stats and language cards currently
return 250×200 and 340×200 SVGs respectively. Their 286px and 389px display widths
give nearly equal heights, fit together within 680px, and allow inline wrapping.
Recheck provider dimensions before changing those widths. No HTML height is set.
