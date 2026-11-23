"""Windows desktop notifications."""


def notify_job_state(job_name: str, job_id: str, old_state: str, new_state: str):
    """Show an operating-system toast for a Slurm state transition."""
    from winotify import Notification

    toast = Notification(
        app_id="HPC Job Manager",
        title="{0} (Job {1})".format(job_name, job_id),
        msg="Job state changed: {0} -> {1}".format(old_state, new_state),
    )
    toast.show()
