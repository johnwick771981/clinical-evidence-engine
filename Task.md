As the next step in our evaluation process, we would like you to complete a take-home technical assignment focused on building a Clinical Evidence Intelligence Engine.

1. Objective
Design and develop a system capable of processing longitudinal clinical records, connecting information across multiple clinical encounters, identifying inconsistencies, and generating structured, evidence-grounded insights using deterministic and programmatic approaches.

2. Core Requirements
A. Clinical Data Processing

Process clinical notes, laboratory reports, medication records, and patient encounter data.

Extract and organize relevant clinical information into a structured representation.

Handle missing values, duplicate records, inconsistent formats, and incomplete information.

Preserve references to the original source documents.

B. Information Retrieval

Implement an efficient mechanism for searching and retrieving relevant clinical information.

Support retrieval based on patient, condition, medication, investigation, and date range.

Retrieve relevant evidence across multiple encounters and document types.

Explain the methodology used to determine relevance.

C. Longitudinal and Temporal Reasoning

Construct a chronological timeline of patient encounters.

Track changes in clinical conditions, medications, and investigation results.

Distinguish historical, active, resolved, negated, and uncertain clinical findings wherever supported by the documentation.

Establish relationships between clinical information across different encounters.

D. Rule-Based Reasoning Engine

Design an extensible reasoning mechanism capable of:

Identifying relationships between diagnoses, symptoms, medications, and investigations.

Detecting potentially contradictory clinical documentation.

Identifying missing or insufficient supporting evidence.

Distinguishing documented facts from rule-derived observations.

Handling ambiguous scenarios without making unsupported conclusions.

Clinical relationships should be based on explicitly defined rules rather than assumptions.

E. Evidence Verification and Traceability

Every generated observation must include:

Supporting source document references.

Relevant source text or structured data.

The applicable rule or reasoning logic.

An evidence status indicating whether the observation is supported, contradictory, or insufficiently documented.

The system should avoid generating conclusions when adequate evidence is unavailable.

F. System Evaluation

Evaluate your solution against relevant metrics, including:

Information extraction accuracy and completeness.

Retrieval precision and recall.

Reasoning accuracy.

Contradiction detection accuracy.

Evidence traceability.

Execution time and resource utilization.

Consistency across repeated executions.

3. Technical Constraints
Large language models, generative AI, pretrained AI models, and external AI inference APIs must not be used within the submitted system.

Rule-based algorithms, regular expressions, dictionaries, indexing mechanisms, databases, graph structures, and conventional search algorithms are permitted.

The system must produce consistent results when executed repeatedly on identical input with the same configuration.

The architecture should allow new clinical rules and document types to be introduced without significant changes to the existing implementation.

4. Assignment Details
Estimated effort: 8–10 hours

Submission deadline: Within 4 days of receiving this email.

Dataset: Synthetic clinical records and supporting data are provided in the attached ZIP file.

Technology: Any suitable programming language, database, framework, or permitted library.

Interface: A command-line interface or API is sufficient. A frontend is not mandatory.

5. Submission Requirements
Please submit the following:

Complete source code with a clear project structure.

README containing setup and execution instructions.

Structured outputs demonstrating the system's capabilities.

Test cases covering standard scenarios and edge cases.

Evaluation results along with the methodology used.

A brief technical summary explaining your architecture, design decisions, engineering trade-offs, limitations, and potential improvements.

We encourage you to document your assumptions and clearly explain how your system handles incomplete, ambiguous, or contradictory information.

We are interested not only in the functionality of your solution but also in how you approach the problem, make engineering decisions, and validate the reliability of your implementation.

If you have any questions or require clarification regarding the assignment, please feel free to reply to this email.

Kindly acknowledge receipt of the assignment and the attached dataset.

We look forward to reviewing your work.