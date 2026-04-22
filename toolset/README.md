# RedCortex Toolset

Python helpers exposed inside agent sandbox kernels.

The package is installed into the sandbox with:

```bash
pip install -e ./toolset
```

Agents normally access it through:

```python
import toolset
```

The active modules provide terminal control and penetration-testing helpers under
`toolset.terminal` and `toolset.pentest`.
