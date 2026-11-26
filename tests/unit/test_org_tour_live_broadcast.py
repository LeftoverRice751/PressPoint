"""Org board and tour-mapping writes tell the kiosk, like news, About and archives."""

from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, Mock, patch

from app.controllers.gears import OrgBoardController as org_module
from app.controllers.kiosk import TourController as tour_module

ORG = "app.controllers.gears.OrgBoardController"
TOUR = "app.controllers.kiosk.TourController"


def _request(**inputs):
    request = Mock()
    request.input.side_effect = lambda key, default=None: inputs.get(key, default)
    request.header.side_effect = (
        lambda name: "XMLHttpRequest" if name == "X-Requested-With" else None
    )
    return request


def _response():
    response = MagicMock()
    response.json.side_effect = lambda payload, status=200: payload
    return response


class OrgBoardTest(TestCase):
    def _run(self, method, *args, member=None, organization=None):
        controller = org_module.OrgBoardController()
        member = member or MagicMock(id=3, organization_id=1, parent_id=None, sort_order=1)
        member.name, member.position, member.photo_path = "Ana", "Editor", ""
        organization = organization or MagicMock(id=1, kind="department")
        organization.name = "CAS"
        with patch(f"{ORG}.Member") as members, patch(f"{ORG}.Organization") as orgs, patch(
            f"{ORG}.KioskBroadcast.section_changed"
        ) as changed, patch.object(
            controller, "_organization_payload", return_value={}
        ), patch.object(controller, "_save_photo", return_value=("org-board/a.png", None)), patch(
            f"{ORG}.member_node", return_value={}
        ), patch(f"{ORG}._normalize_uploaded_photo", return_value=object()):
            members.find.return_value = member
            members.create.return_value = member
            members.all.return_value = []
            orgs.find.return_value = organization
            orgs.all.return_value = []
            orgs.create.return_value = organization
            orgs.normalize_kind.return_value = "department"
            orgs.label_for.return_value = "Department"
            getattr(controller, method)(*args)
        return changed

    def test_every_write_broadcasts_once(self):
        cases = {
            "store": (_request(name="A", position="B", organization_id="1"), Mock(), _response()),
            "update": (_request(member_id="3", name="A", position="B"), Mock(), _response()),
            "photo": (_request(member_id="3"), Mock(), _response()),
            "destroy": (_request(member_id="3"), _response()),
            "store_organization": (_request(name="New", kind="department"), _response()),
            "update_organization": (_request(organization_id="1", name="New"), _response()),
            "destroy_organization": (_request(organization_id="1"), _response()),
        }
        for method, args in cases.items():
            with self.subTest(method):
                self._run(method, *args).assert_called_once_with("org-chart")

    def test_reorder_broadcasts(self):
        controller = org_module.OrgBoardController()
        a, b = SimpleNamespace(id=1, name="A", organization_id=1, parent_id=None), None
        b = SimpleNamespace(id=2, name="B", organization_id=1, parent_id=None)
        with patch.object(controller, "_all_members", return_value=[a, b]), patch.object(
            controller, "_sibling_group", return_value=[a, b]
        ), patch.object(controller, "_renumber_group"), patch.object(
            controller, "_organization_payload", return_value={}
        ), patch(f"{ORG}.KioskBroadcast.section_changed") as changed:
            controller.reorder(_request(member_id="2", direction="earlier"), _response())
        changed.assert_called_once_with("org-chart")

    def test_a_refused_write_is_silent(self):
        self._run("store", _request(), Mock(), _response()).assert_not_called()


class TourMappingTest(TestCase):
    def test_saving_a_mapping_broadcasts_and_a_refusal_does_not(self):
        with patch(f"{TOUR}.TourScenes") as scenes, patch(
            f"{TOUR}.KioskBroadcast.section_changed"
        ) as changed:
            scenes.where.return_value.first.return_value = MagicMock()
            tour_module.TourController().store(_request(), _response())
            changed.assert_not_called()
            tour_module.TourController().store(_request(scene_id="0-jst-1"), _response())
        changed.assert_called_once_with("virtual-tour")
