# When worker credit runs out

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="usage-dark.svg">
  <img src="usage.svg" width="640" alt="In this example, attempt start checks available meters and logs advice. Items 1 and 2 use the first-choice worker provider until it runs out of credit. The coordinator sends eligible new attempts 3 and 5 to a same-tier model at another provider. You chose the model for item 4, so it waits with one scheduled recheck. After the worker quota resets, the coordinator checks that credit is available and restores the first choice. Here, item 4 runs next, followed by 6.">
</picture>

Switching worker providers requires the full setup and an available second provider. The coordinator follows a written rule for exhausted credit only. Meter readings can be unavailable and do not block dispatch. When a model you chose runs out of credit, the coordinator can ask you or wait. If it waits, it records the reported quota reset time in todo.md and sets one timer just after it. A generic retry time can reflect pacing. If credit is still exhausted at the recheck, the coordinator records the next reported reset and sets one new timer. This worker policy cannot switch the coordinator’s own provider. If that provider runs out, the coordinator must wait for credit.

## Which attempts can switch

The [full setup](full-setup.md) can send eligible new attempts to a second worker provider
that is already set up and available. Claude Code alone uses Claude workers.
The [written policy](../skills/_shared/README.md#1-routing-in-todomd) governs the coordinator’s choice.
The meter hook logs advice when it can read the selected provider’s meters.

The [registry](../skills/_shared/model-registry.json) pairs models across providers for exhausted
credit. Crashes, bad results and cheaper rates are outside that rule. Tier pairs can differ
in quality. If a fallback puts a producer and reviewer in the same model family, the coordinator
moves the reviewer to another family.

When the coordinator’s own provider runs out of credit, the run stops until credit returns.
The run folder still holds the queue and reports.

## After a managed context reset

Pending timers survive within the same session. The usage rule says to keep a listed timer. If the pack supplies a list that omits the waiting item’s timer, set it again from the recorded time, even though the item is waiting. If that time has passed, check usage now. Without a timer list, avoid duplicating a timer that may still exist.

[What the run keeps](memory.md) explains how the state pack rebuilds the session.
