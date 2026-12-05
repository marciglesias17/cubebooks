"""Inline SVG QR codes for TOTP enrolment.

Built on reportlab (already a dependency for the PDF engine) rather than a new
package: `api` and `worker` are separate Docker images, so every added
dependency is one more image that must be rebuilt in lockstep.

`QrCodeWidget.qr.modules` is reportlab internal API. It is used instead of the
public `renderSVG.drawToString()` because that renders one <rect> per module —
~79 KB for a typical otpauth URI, against ~2 KB here. `test_two_factor.py`
asserts the SVG is well-formed, so a reportlab upgrade that moves the attribute
fails the suite instead of shipping a broken enrolment screen.
"""

# Modules of white space required around the symbol by the QR spec; without it
# many phone scanners refuse to lock on.
_QUIET_ZONE = 4


def otpauth_qr_svg(uri: str) -> str:
    """Render `uri` as a self-contained SVG string, one <rect> per run of dark
    modules. Fixed black-on-white: a QR must keep its contrast in dark mode.

    reportlab is imported here, not at module scope, following the policy
    contracts/pdfops.py documents: importing it pulls in reportlab.graphics ->
    platypus -> pyphen, ~260 ms on every process that loads the auth router —
    which is every api and worker container, on every start.
    """
    from reportlab.graphics.barcode.qr import QrCodeWidget

    widget = QrCodeWidget(uri)
    widget.draw()  # populates the module matrix
    modules = widget.qr.modules
    n = len(modules)
    side = n + 2 * _QUIET_ZONE

    rects: list[str] = []
    for y, row in enumerate(modules):
        x = 0
        while x < n:
            if not row[x]:
                x += 1
                continue
            run = x
            while run < n and row[run]:
                run += 1
            rects.append(
                f'<rect x="{x + _QUIET_ZONE}" y="{y + _QUIET_ZONE}" '
                f'width="{run - x}" height="1"/>'
            )
            x = run

    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {side} {side}" '
        f'shape-rendering="crispEdges" role="img" '
        f'aria-label="Codigo QR de configuracion de doble factor">'
        f'<rect width="{side}" height="{side}" fill="#fff"/>'
        f'<g fill="#000">{"".join(rects)}</g>'
        f"</svg>"
    )
