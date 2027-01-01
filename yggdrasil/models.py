from datetime import datetime, timezone

from .extensions import db


parent_child = db.Table(
    "parent_child",
    db.Column("parent_id", db.Integer, db.ForeignKey("person.id"), primary_key=True),
    db.Column("child_id", db.Integer, db.ForeignKey("person.id"), primary_key=True),
    db.CheckConstraint("parent_id != child_id", name="ck_parent_child_not_self"),
)

partnership = db.Table(
    "partnership",
    db.Column("person_id", db.Integer, db.ForeignKey("person.id"), primary_key=True),
    db.Column("partner_id", db.Integer, db.ForeignKey("person.id"), primary_key=True),
    db.CheckConstraint("person_id < partner_id", name="ck_partnership_order"),
)


class Person(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    first_name = db.Column(db.String(120), nullable=False)
    middle_name = db.Column(db.String(120), nullable=False, default="")
    last_name = db.Column(db.String(120), nullable=False, default="")
    sex = db.Column(db.String(20), nullable=False, default="")
    birth_date = db.Column(db.String(80), nullable=False, default="")
    birth_place = db.Column(db.String(240), nullable=False, default="")
    baptism_date = db.Column(db.String(80), nullable=False, default="")
    baptism_place = db.Column(db.String(240), nullable=False, default="")
    death_date = db.Column(db.String(80), nullable=False, default="")
    death_place = db.Column(db.String(240), nullable=False, default="")
    notes = db.Column(db.Text, nullable=False, default="")

    parents = db.relationship(
        "Person",
        secondary=parent_child,
        primaryjoin=id == parent_child.c.child_id,
        secondaryjoin=id == parent_child.c.parent_id,
        back_populates="children",
        order_by="Person.last_name, Person.first_name",
    )
    children = db.relationship(
        "Person",
        secondary=parent_child,
        primaryjoin=id == parent_child.c.parent_id,
        secondaryjoin=id == parent_child.c.child_id,
        back_populates="parents",
        order_by="Person.last_name, Person.first_name",
    )
    partners = db.relationship(
        "Person",
        secondary=partnership,
        primaryjoin=id == partnership.c.person_id,
        secondaryjoin=id == partnership.c.partner_id,
        backref=db.backref(
            "partnered_by",
            primaryjoin=id == partnership.c.partner_id,
            secondaryjoin=id == partnership.c.person_id,
        ),
        order_by="Person.last_name, Person.first_name",
    )
    attachments = db.relationship(
        "Attachment",
        back_populates="person",
        cascade="all, delete-orphan",
        order_by="Attachment.created_at.desc()",
    )

    @property
    def full_name(self):
        return " ".join(
            part for part in (self.first_name, self.middle_name, self.last_name) if part
        )

    @property
    def profile_image(self):
        return next((item for item in self.attachments if item.category == "profile"), None)


class MarriageEvent(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    person_one_id = db.Column(db.Integer, nullable=False)
    person_two_id = db.Column(db.Integer, nullable=False)
    date = db.Column(db.String(80), nullable=False, default="")
    place = db.Column(db.String(240), nullable=False, default="")
    __table_args__ = (
        db.ForeignKeyConstraint(
            ["person_one_id", "person_two_id"],
            ["partnership.person_id", "partnership.partner_id"],
            name="fk_marriage_event_partnership",
        ),
        db.CheckConstraint("person_one_id < person_two_id", name="ck_marriage_event_pair_order"),
    )


class Attachment(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    person_id = db.Column(db.Integer, db.ForeignKey("person.id"), nullable=False, index=True)
    category = db.Column(db.String(32), nullable=False)
    label = db.Column(db.String(160), nullable=False)
    original_name = db.Column(db.String(255), nullable=False)
    stored_name = db.Column(db.String(80), nullable=False, unique=True)
    content_type = db.Column(db.String(120), nullable=False)
    created_at = db.Column(
        db.DateTime, nullable=False, default=lambda: datetime.now(timezone.utc)
    )
    person = db.relationship("Person", back_populates="attachments")


class ImportBatch(db.Model):
    id = db.Column(db.String(32), primary_key=True)
    source_name = db.Column(db.String(255), nullable=False)
    payload = db.Column(db.Text, nullable=False)
    warnings = db.Column(db.Text, nullable=False, default="[]")
    created_at = db.Column(
        db.DateTime, nullable=False, default=lambda: datetime.now(timezone.utc)
    )
