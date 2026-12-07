---
name: behavior-contract
description: Defines and checks the UI behavior contract (keyboard, focus, Esc, hover, states) from behaviors.yaml and the design system. Use when planning or validating UI work in lab P1, P4 or P6.
---

# behavior-contract

`behaviors.yaml` in the project root holds the rules every interactive element must meet, for example:

```yaml
dialog:
  - Esc closes and returns focus to the trigger
  - Tab stays inside while open
menu:
  - Arrow keys move, Enter selects, Esc closes
any:
  - visible focus ring
  - hover then hover-out restores the original style
```

- ds-scanner lists the design-system components and their contract.
- rev-ui-code flags native elements or ad-hoc styles where a component exists.
- ui-validator turns each rule into a scripted Playwright probe and checks it on the DOM; passing
  probes become Playwright tests under the test lock.
