from apps.projects.services import create_project


def make_project(owner, name="Checkout QA", target_url="https://shop.example.test"):
    return create_project(
        owner, project_data={"name": name, "description": "Checkout automation"}, target_url=target_url
    )
