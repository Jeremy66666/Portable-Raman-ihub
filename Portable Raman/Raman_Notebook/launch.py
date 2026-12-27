async def run(session_id):
    """Use the selected kernel, or dispatch one cell to Raman ML from the iHub Python 3 editor."""
    import sys
    from pathlib import Path
    import runpy

    home = Path.home() / "work/.raman-ml"
    if Path(sys.prefix) == home / "env":
        return runpy.run_path(str(home / "analysis.py"))["analyze"](session_id)
    if Path(sys.prefix) != Path("/opt/conda"):
        raise RuntimeError("Please select Python (Raman ML) or the iHub Python 3 kernel.")

    # This iHub build may start generic Python 3 even when the notebook requests Raman ML.
    # Always run the model and plots inside the dedicated kernel.
    print("iHub Python 3 → Python (Raman ML)   |   Starting a separate kernel for this run…",flush=True)
    import nbformat
    from nbclient import NotebookClient
    from IPython.display import display
    code = ("import runpy\n"
            f"report = runpy.run_path({str(home / 'analysis.py')!r})['analyze']({session_id!r})")
    nb = nbformat.v4.new_notebook(cells=[nbformat.v4.new_code_cell(code)])
    runner = NotebookClient(nb,kernel_name="raman-ml",timeout=300,allow_errors=False)
    # The embedded editor stops listening at execute_reply. Publish the full report
    # before shutting down the child kernel, and flush text on the IOPub channel.
    async with runner.async_setup_kernel(cwd=str(home)):
        await runner.async_execute_cell(nb.cells[0], 0)
        for part in nb.cells[0].outputs:
            if part.output_type == "stream":
                print(part.text,end="",flush=True)
            elif part.output_type == "display_data":
                display(dict(part.data),raw=True,metadata=dict(part.metadata))
        sys.stdout.flush()
