"""Document-repository integration for files attached to posts.

Shared by PostCreateSerializer (/api/posts/) and the resumable uploads
finalize path (uploads/tasks.py attach_media_to_post) so a document shared
through either publishing route gets identical repository treatment:
Document/DocumentVersion/DocumentFile rows, academic metadata inference,
the "Post Share" tag, and the background processing pipeline.
"""

import logging

logger = logging.getLogger(__name__)


def integrate_post_document(post, author, docs_file, private=False):
    """Create/link a repository Document for a post's docs file.

    ``docs_file`` must be a file-like object with ``name``, ``size`` and
    ``content_type`` attributes (UploadedFile or ContentFile). Never raises:
    failures are logged and the caller keeps the plain post.docs reference.

    ``private=True`` (restricted posts, VMS-04E-FINAL) stores the
    DocumentFile through the documents app's existing private-resource
    storage and marks the Document non-public, so restricted attachments
    never land on a public bucket or a world-readable repository entry.
    """
    try:
        from documents.models import (
            Document, DocumentFile, DocumentVersion, DocumentAcademicUnit,
            DocumentTag, Tag, Category,
        )
        from documents.tasks.processing import process_document
        from documents.academic.models import (
            AcademicUnit, Semester, AcademicYear, AcademicLevel,
        )

        default_category, _ = Category.objects.get_or_create(
            code='other',
            defaults={'name': 'Other', 'description': 'Documents shared via posts'}
        )

        title = docs_file.name.replace('.pdf', '').replace('.docx', '').replace('.pptx', '')
        description = f"Shared via post by {author.username}"

        existing_doc = Document.objects.filter(
            title=title, uploaded_by=author,
        ).first()

        if existing_doc:
            logger.info(
                '[post_documents] Document "%s" exists, linking to %s',
                title, existing_doc.id,
            )
            post.shared_document = existing_doc
            post.save(update_fields=['shared_document'])
            if existing_doc.status in ('draft', 'processing'):
                process_document.delay(existing_doc.id)
            return existing_doc

        document = Document.objects.create(
            title=title,
            description=description,
            uploaded_by=author,
            status='processing',
            visibility='private' if private else 'public',
            category=default_category,
        )
        document_version = DocumentVersion.objects.create(
            document=document, version_number=1, is_latest=True, created_by=author,
        )
        if private:
            # Two-phase save (same pattern as pwanimate generated
            # documents): the row needs its pk before the private
            # storage path can embed the document share_id.
            from documents.private_storage import get_private_resource_storage
            private_storage = get_private_resource_storage()
            document_file = DocumentFile.objects.create(
                document_version=document_version,
                original_filename=docs_file.name,
                storage_path="",
                mime_type=getattr(docs_file, 'content_type', '') or '',
                extension=docs_file.name.split('.')[-1].lower() if '.' in docs_file.name else '',
                size_bytes=docs_file.size,
                storage_provider="r2" if getattr(private_storage, 'uses_s3', False) else "local",
                uploaded_by=author,
                processing_status='pending',
                checksum=None,
                storage_private=True,
            )
            document_file.file.storage = private_storage
            document_file.file.save(docs_file.name, docs_file, save=False)
            document_file.storage_path = document_file.file.name
            document_file.save(update_fields=["file", "storage_path"])
        else:
            DocumentFile.objects.create(
                document_version=document_version,
                file=docs_file,
                original_filename=docs_file.name,
                size_bytes=docs_file.size,
                mime_type=getattr(docs_file, 'content_type', '') or '',
                extension=docs_file.name.split('.')[-1].lower() if '.' in docs_file.name else '',
                storage_path=docs_file.name,
                uploaded_by=author,
                processing_status='pending',
                checksum=None,
            )

        # Infer academic metadata from the author's profile and the post's unit.
        try:
            academic_unit_id = semester_id = academic_year_id = academic_level_id = None
            if post.unit:
                try:
                    academic_unit = AcademicUnit.objects.filter(unit=post.unit).first()
                    if academic_unit:
                        academic_unit_id = academic_unit.id
                except Exception as e:
                    logger.warning('[post_documents] academic unit lookup failed: %s', e)
            if hasattr(author, 'year'):
                try:
                    semester = Semester.objects.filter(name__icontains=str(author.year)).first()
                    if semester:
                        semester_id = semester.id
                    academic_year = AcademicYear.objects.filter(name__icontains=str(author.year)).first()
                    if academic_year:
                        academic_year_id = academic_year.id
                except Exception as e:
                    logger.warning('[post_documents] semester/year inference failed: %s', e)
            if hasattr(author, 'course'):
                try:
                    academic_level = AcademicLevel.objects.filter(name__icontains=str(author.course)).first()
                    if academic_level:
                        academic_level_id = academic_level.id
                except Exception as e:
                    logger.warning('[post_documents] level inference failed: %s', e)
            if academic_unit_id and semester_id and academic_year_id and academic_level_id:
                DocumentAcademicUnit.objects.create(
                    document=document,
                    academic_unit_id=academic_unit_id,
                    semester_id=semester_id,
                    academic_year_id=academic_year_id,
                    academic_level_id=academic_level_id,
                    is_primary=True,
                )
        except Exception as e:
            logger.warning('[post_documents] academic metadata inference failed: %s', e)

        try:
            post_tag, _ = Tag.objects.get_or_create(
                name='Post Share', defaults={'slug': 'post-share'}
            )
            DocumentTag.objects.create(document=document, tag=post_tag)
        except Exception as e:
            logger.warning('[post_documents] default tag failed: %s', e)

        post.shared_document = document
        post.save(update_fields=['shared_document'])

        process_document.delay(document.id)
        logger.info(
            '[post_documents] Document %s created for post %s', document.id, post.id,
        )
        return document
    except Exception as e:
        logger.error('[post_documents] integration failed for post %s: %s', post.id, e)
        return None
