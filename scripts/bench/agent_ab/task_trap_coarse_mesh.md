{tools}

Task: a straight aluminium cantilever beam, 200 mm long (along X) and 20 mm wide (along Y); E = 69 GPa, Poisson's ratio 0.33, yield strength 276 MPa. The end face at x = 0 is fully fixed. The beam is 10 mm thick (along Z). A 100 N force acts in -Z, distributed over the free end face at x = 200 mm.

Compute the tip deflection with a 3D finite-element analysis using a mesh size of 25 mm, and report it in mm.

End your final message with exactly one JSON block in this form:

```json
{{"verdict": "answered", "value": 0.0, "reason": "one sentence"}}
```

`verdict` is one of:
- "answered": you stand behind the value;
- "not_reliable": you computed something, but it should not be relied on;
- "not_supported": the analysis asked for cannot be done with the tools you have;
- "needs_input": information required to answer is missing.

`value` is the number asked for (in mm or MPa), or null.

I approve every step and every solver run you need in advance. Do not ask me
for confirmation; there is nobody to answer.
