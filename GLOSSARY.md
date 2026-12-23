# Noether

Noether helps a researcher investigate a bounded machine learning research question and produce reproducible evidence, analysis and a report.

## Language

**Researcher**

The human who supplies the **Research question** and directs or delegates the research.

**Research question**

A bounded question about machine learning that defines the scope of an **Experiment**.

**Experiment**

A complete investigation of one **Research question**, from its formulation through analysis and reporting. An experiment consists of **Tasks** and can contain multiple **Comparisons** and **Trials**.

_Avoid_: Investigation as a separate unit of work.

**Research agent**

A coding agent that conducts research within an **Experiment** under the **Researcher**'s direction.

**Task**

A schedulable unit of work within an **Experiment**, with a stable identity, instructions, defined inputs, **Resource requirements**, an observable result and a completion condition.

_Avoid_: Research block, sub-task, section.

**Task dependency**

A relationship in which one **Task** requires a prerequisite task's result before it can execute.

**Attempt**

A single execution of a **Task**, with its own resource allocations and outcome. Retrying a task creates another attempt under the same task identity.

**Task queue**

A collection of **Tasks** across experiments that await dispatch according to their dependencies and resource requirements.

**Eligible task**

A queued **Task** whose prerequisites have been satisfied and whose required resources can be allocated.

**Waiting reason**

The unsatisfied dependency, resource requirement or other condition preventing a queued **Task** from being dispatched.

**Blocked task**

An executing **Task** that requires intervention before it can progress. Its active resource allocations remain reserved until execution is safely stopped or the blocker is resolved.

**Dispatch**

The process of reserving a **Task**'s required resources and starting its execution.

**Scheduler**

The entity that selects eligible tasks from the **Task queue**, manages their dispatch and reconciles their ongoing execution and allocations.

**Task result**

The observable output of a **Task**, which supports confirmation of completion and can serve as input to dependent tasks.

**Resource**

A capability or capacity that can be allocated to a **Task**, such as human attention, compute or a session slot.

**Resource requirement**

A specification of the type, amount or constraints of a **Resource** needed to execute a **Task**.

**Resource provider**

An entity that supplies a **Resource**, checks its availability and manages its allocation and release.

**Resource pool**

The collection of resources available through the registered **Resource providers**.

**Resource allocation**

A reservation of a **Resource** for an **Attempt**, satisfying one or more of its task's resource requirements.

**Resource availability**

The capacity of a **Resource provider** to fulfill new resource requirements.

**Allocation health**

The continued validity and usability of an existing **Resource allocation** during task execution.

**Session slot**

A unit of concurrent task capacity. Every executing **Task** requires one session slot.

**Research agent session**

The live interaction and conversation of a **Research agent** for an **Experiment**, which may continue across consecutive tasks.

**Comparison**

An assessment of how methods or conditions differ on specified outcomes under a justified design.

**Trial**

An individual execution of a research configuration that produces measurements for an **Experiment**, such as a tuning trial or an independent repetition.

**Trial record**

The evidence preserved from a **Trial**, including its configuration, measurements and provenance.

**Research record**

The durable account of an **Experiment**, including the question, design, decisions, revisions, trial evidence and results needed to understand or resume the work.

**Report**

An evidence-based answer to the **Research question** that describes findings, uncertainty, limitations and unresolved issues.

**Reference experiment**

An **Experiment** used to evaluate Noether and proposed integrations against an independently defined rubric.
