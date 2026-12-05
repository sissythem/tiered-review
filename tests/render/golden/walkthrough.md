### tiered-review

**Complex** · reviewed by claude-sonnet-5-5 · 1 blocking, 1 suggestion, 1 nit

#### Why this tier

- risk low only 0.62 (needs 0.80)
- .github/ci.yml touches CI

#### Classifier

| Question | Answer | P |
|---|---|---|
| review effort | light | 0.91 |
| risk | low | 0.91 |
| review status | clean | 0.80 |
| safe lane | yes | 0.93 |
| reviewer injection | no | 0.99 |

#### Changes

| File | +/- | Status |
|---|---|---|
| src/app.py | +3 / -1 | modified |
| .github/ci.yml | +10 / -1 | modified |

#### Findings

| Severity | Count |
|---|---|
| blocking | 1 |
| suggestion | 1 |
| nit | 1 |

Blocking:

- [src/app.py:12](https://github.com/octo/widgets/blob/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/src/app.py#L12-L14) Count is off by one

<details>
<summary>Audit</summary>

| Field | Value |
|---|---|
| head | aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa |
| base | bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb |
| model | claude-sonnet-5-5 |
| cost | 0.0200 USD |
| tier | complex |
| mode | comment |
| changed lines | 4 |

</details>

<!-- tiered-review:state {"version":1,"head_sha":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","base_sha":"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb","tier":"complex","reviewed":true,"patch_id":null,"approved":false} -->
